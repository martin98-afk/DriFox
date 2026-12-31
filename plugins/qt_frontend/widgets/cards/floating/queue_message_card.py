# -*- coding: utf-8 -*-
"""排队消息卡片 —— 智能体运行时用户排队的待发送消息

行为契约
--------
- 主程序通过 CardManager 显隐本卡片；队列空时主程序 hide_card；
- 每条排队消息一行：「插入」「编辑」「删除」三个图标按钮；
- 「插入」→ insertRequested(msg_id)：立即注入当前对话流（不停 worker）；
- 「编辑」→ 行内编辑，回车/失焦保存 emit editRequested(msg_id, new_text)，Esc 取消；
- 「删除」→ removeRequested(msg_id)：移出队列；
- 卡片不自管数据，set_entries 按 msg_id 增量刷新（单一数据源在 main_widget）；
- 高度精确跟随内容：提供 heightForWidth + heightChanged（见下方"高度契约"）；
- 无 TTL（区别于 UndoDeleteCard）。

托盘负责底色和圆角，队列只绘制标题、消息与操作。
"""

from __future__ import annotations

from typing import cast

from PyQt5.QtCore import QEvent, QRectF, QSize, Qt, pyqtBoundSignal, pyqtSignal
from PyQt5.QtGui import QFocusEvent, QKeyEvent, QPainter
from PyQt5.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ....qt.controls import LineEdit, TransparentToolButton, _Field
from ....utils.appearance import get_font_family_css, get_icon
from ....utils.design_tokens import (
    Colors,
    ControlMetrics,
    font_size_css,
    get_unified_scrollbar_style,
    qcolor_from_token,
)
from ....utils.motion import HoverMotion
from ...elided_label import _ElidedLabel
from ..card_container import CardContainer


def summarize_entry_text(text: str, limit: int = 80) -> str:
    """排队条目摘要：压缩空白 + 单行截断"""
    collapsed = " ".join((text or "").split())
    if len(collapsed) > limit:
        return collapsed[: limit - 1] + "…"
    return collapsed


class _QueueRow(QWidget):
    """轻扫整行时只过渡底色，按钮和序号始终原位。"""

    _hover = None

    def enterEvent(self, a0):
        if self._hover is None and self.isEnabled():
            self._hover = HoverMotion(self)
            self._hover.set_hovered(True)
        super().enterEvent(a0)

    def paintEvent(self, a0):
        if self._hover is not None and self._hover.progress:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setOpacity(self._hover.progress)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(qcolor_from_token(Colors.HOVER_BG))
            painter.drawRoundedRect(QRectF(self.rect()), ControlMetrics.RADIUS, ControlMetrics.RADIUS)
            painter.end()


class _QueueEditor(LineEdit):
    """单行紧凑布局沿用共享输入框的焦点、选区和主题反馈。"""

    def _style(self, c):
        return super()._style(c) + f"QLineEdit {{ padding: 2px 8px; {get_font_family_css()} {font_size_css(13)} }}"


class _MultilineEditor(_Field, QPlainTextEdit):
    """按可见段落排版，避免把整份日志放进单行编辑器逐键重排。"""

    _selector = "QPlainTextEdit"
    returnPressed = pyqtSignal()

    def __init__(self, text, parent):
        super().__init__(parent)
        self.setTabChangesFocus(True)
        doc = self.document()
        assert doc is not None
        doc.setDocumentMargin(0)
        self.setAccessibleName("编辑排队消息")
        self.setAccessibleDescription("回车保存，Shift + 回车换行，Esc 取消")
        self._original = text
        self.setPlainText(text)
        self.ensurePolished()
        # 原生排版后取实际内边距，避免只露出下一行的上半截。
        inset = self.height() - self.contentsRect().height()
        lines = min(doc.blockCount(), 3)
        self.setFixedHeight(max(QueueMessageCard.ROW_H, lines * self.fontMetrics().lineSpacing() + inset + 1))

    def _sync_style(self):
        super()._sync_style()
        if bar := self.verticalScrollBar():
            bar.setStyleSheet(get_unified_scrollbar_style(4))

    def _style(self, c):
        return super()._style(c) + f"QPlainTextEdit {{ padding: 2px 8px; {get_font_family_css()} {font_size_css(13)} }}"

    def text(self):
        # 不编辑时保留原始换行。编辑后仅转换 Qt 的段落标记，保留不换行空格。
        doc = self.document()
        if doc is None or not doc.isModified():
            return self._original
        return doc.toRawText().replace("\u2029", "\n")

    def keyPressEvent(self, e):
        if e is not None and e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if int(e.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                self.insertPlainText("\n")
            else:
                cast(pyqtBoundSignal, self.returnPressed).emit()
            e.accept()
            return
        super().keyPressEvent(e)


class QueueMessageCard(QWidget):
    """排队消息卡片（页眉 + 多条排队消息）"""

    # ── 视觉常量（改版集中处，便于与 UndoDeleteCard 保持同族）──
    MAX_VISIBLE_ROWS = 4
    HEADER_H = 34  # 页眉行高
    ROW_H = 32  # 条目行高
    BTN_SIZE = 24  # 图标按钮边长

    insertRequested = pyqtSignal(str)  # msg_id：立即注入该条（不停 worker）
    removeRequested = pyqtSignal(str)  # msg_id：移出队列
    editRequested = pyqtSignal(str, str)  # msg_id, new_text：编辑保存
    # 内容高度变化：容器据此重算高度（add_card 已通用接线 → _schedule_expand）。
    # 不能只依赖卡片 Resize 事件——展开/折叠动画窗口内 Resize 会被容器守卫
    # 丢弃（防自激），窗口过后几何不再变化 → 容器永久锁在旧高度（多条时
    # 第 2 行起被裁切的根因）。
    heightChanged = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._editor: _QueueEditor | _MultilineEditor | None = None  # 当前行内编辑器
        self._editing_id: str | None = None
        # 高度严格跟随内容：出入栈行数变化时容器高度同步收缩/展开
        # （否则 dock 模式下容器锁在首次展开高度，出栈后底部留白）
        self.setProperty(CardContainer.FOLLOW_CONTENT_PROP, True)
        # 自定义 QWidget 子类的 QSS 背景/边框需要显式开启，否则不绘制
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        # 容器动画豁免：条目增删走 snap 直落终值。容器 200ms 高度动画在真实环境
        # （流式输出挤压 BOTTOM 停靠区 + 动画中途 stop/restart）下中间态暴露为
        # 视觉跳闪；条目变化是高频小操作，直接落位观感更稳（与 CommandCard 同款）。
        self.setProperty(CardContainer.NO_ANIMATION_PROP, True)
        self.setVisible(False)
        # 聊天窗口需要先注册信号和托盘位置，首条消息入队时再建滚动区。
        self._list_layout = None
        self._drawer_expanded = None
        self._entries: list[tuple[str, str]] = []

    # ───────────────────────────────────────────────────────────
    # 样式
    # ───────────────────────────────────────────────────────────

    def refresh_style(self):
        """刷新样式（主题切换 / 字号变更时调用）"""
        if self._list_layout is None:
            return
        Colors.refresh()
        self.setStyleSheet("QueueMessageCard { background: transparent; border: none; }")
        self._icon_label.setPixmap(get_icon("todo").pixmap(14, 14))
        if bar := self._scroll.verticalScrollBar():
            bar.setStyleSheet(get_unified_scrollbar_style(4))
        self._title_label.setStyleSheet(f"""
            QLabel {{
                color: {Colors.TEXT_PRIMARY};
                {get_font_family_css()} {font_size_css(13)};
                font-weight: 600;
                background: transparent;
            }}
        """)
        # 数量与自动发送提示都使用次要文字色。
        self._count_label.setStyleSheet(f"""
            QLabel#queueCount {{
                color: {Colors.TEXT_SECONDARY};
                {get_font_family_css()} {font_size_css(11)};
                background: transparent;
            }}
        """)
        # hint 降级：11px 次要色（旧版 13px 与标题同色，主次不分）
        self._hint_label.setStyleSheet(f"""
            QLabel {{
                color: {Colors.TEXT_SECONDARY};
                {get_font_family_css()} {font_size_css(11)};
                background: transparent;
            }}
        """)
        self._refresh_rows_style()

    def _refresh_rows_style(self):
        """条目行样式（主题切换 / 字号变更时全量补刷）"""
        for row in self._rows():
            self._style_row(row)

    def _style_row(self, row: QWidget):
        """单行样式应用（新建行即时调用；复用行不重刷，避免整表 setStyleSheet 开销）"""
        row.update()
        idx = row.findChild(QLabel, "queueRowIndex")
        if idx is not None:
            idx.setStyleSheet(f"""
                QLabel#queueRowIndex {{
                    color: {Colors.TEXT_SECONDARY};
                    {get_font_family_css()} {font_size_css(11)};
                    background: transparent;
                }}
            """)
        for label in row.findChildren(QLabel):
            if label.objectName() == "queueRowText":
                label.setStyleSheet(f"""
                    QLabel#queueRowText {{
                        color: {Colors.TEXT_PRIMARY};
                        {get_font_family_css()} {font_size_css(13)};
                        background: transparent;
                    }}
                """)
        if self._editor is not None and self._editor.parentWidget() is row:
            self._editor._sync_style()

    def _rows(self) -> list:
        """按布局顺序返回条目行（顺序 = 发送顺序，勿用 findChildren 的任意序）"""
        rows = []
        if self._list_layout is None:
            return rows
        for i in range(self.entry_count):
            item = self._list_layout.itemAt(i)
            w = item.widget() if item is not None else None
            if w is not None and w.objectName() == "queueRow":
                rows.append(w)
        return rows

    # ───────────────────────────────────────────────────────────
    # 构建
    # ───────────────────────────────────────────────────────────

    def _setup_ui(self):
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 页眉行
        self._header = QWidget(self)
        self._header.setObjectName("queueHeader")
        self._header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._header.setFixedHeight(self.HEADER_H)
        header_layout = QHBoxLayout(self._header)
        header_layout.setContentsMargins(12, 0, 12, 0)
        header_layout.setSpacing(8)

        self._icon_label = QLabel(self._header)
        self._icon_label.setFixedSize(16, 16)
        self._icon_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        header_layout.addWidget(self._icon_label)

        self._title_label = QLabel("排队消息", self._header)
        self._title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        header_layout.addWidget(self._title_label)

        self._count_label = QLabel("", self._header)
        self._count_label.setObjectName("queueCount")
        self._count_label.setFixedHeight(22)
        self._count_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._count_label.setVisible(False)
        header_layout.addWidget(self._count_label)

        header_layout.addStretch()

        self._hint_label = QLabel("结束后自动发送", self._header)
        self._hint_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._hint_label.setToolTip("智能体结束后按顺序自动依次发送")
        header_layout.addWidget(self._hint_label)
        root.addWidget(self._header)

        # 条目区
        self._list_container = QWidget(self)
        self._list_layout = QVBoxLayout(self._list_container)
        self._list_layout.setContentsMargins(6, 4, 6, 6)
        self._list_layout.setSpacing(1)
        self._scroll = QScrollArea(self)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._scroll.setWidget(self._list_container)
        self._list_container.setAutoFillBackground(False)
        if viewport := self._scroll.viewport():
            viewport.setAutoFillBackground(False)
        self._scroll.setFixedHeight(self._list_height())
        root.addWidget(self._scroll)

        # 样式必须在子控件创建后应用（refresh_style 直接引用这些属性）
        self.refresh_style()

    # ───────────────────────────────────────────────────────────
    # 高度契约（容器 follow_content 分支取高接口）
    # ───────────────────────────────────────────────────────────

    def _list_height(self) -> int:
        """短队列按内容取高；长队列在托盘内部滚动。"""
        assert self._list_layout is not None
        n = min(self.MAX_VISIBLE_ROWS, self._list_layout.count())
        margins = self._list_layout.contentsMargins()
        spacing = self._list_layout.spacing()
        height = n * self.ROW_H + spacing * max(0, n - 1)
        if isinstance(self._editor, _MultilineEditor):
            height += self._editor.height() - self.ROW_H
            height = min(height, self.MAX_VISIBLE_ROWS * (self.ROW_H + spacing) - spacing)
        return margins.top() + margins.bottom() + height

    def hasHeightForWidth(self):
        # 与 CommandCard 同款：供容器 _follow_content_natural_h 精确取高
        return True

    def heightForWidth(self, a0):
        """按行数返回卡片目标高度（容器 follow_content 分支的直接输入）"""
        if self._list_layout is None:
            return 0
        header = 0 if self._header.isHidden() else self.HEADER_H
        return header + (0 if self._scroll.isHidden() else self._list_height())

    @property
    def entry_count(self) -> int:
        return self._list_layout.count() if self._list_layout is not None else 0

    def set_drawer_expanded(self, expanded: bool | None):
        """None 恢复独立队列。共用抽屉时由顶栏显示标题，切换时保留行和滚动位置。"""
        self._drawer_expanded = expanded
        if self._list_layout is None:
            return
        self._header.setVisible(expanded is None)
        self._scroll.setVisible(expanded is not False)
        self.updateGeometry()

    # ───────────────────────────────────────────────────────────
    # 对外 API
    # ───────────────────────────────────────────────────────────

    def set_entries(self, entries: list):
        """按 msg_id 增量刷新条目列表：已有行复用不重建，只增删变化行

        旧实现全量销毁重建，每次入队整卡重刷（hover 态丢失 + 视觉突变）。
        现复用行控件：追加/移除时已有行零变化，编辑中的行不被打断。

        Args:
            entries: [{"id": str, "text": str}]，顺序即发送顺序
        """
        if self._list_layout is None:
            if not entries:
                return
            self._setup_ui()
            if self._drawer_expanded is not None:
                self.set_drawer_expanded(self._drawer_expanded)
        updated = [(str(entry.get("id", "")), str(entry.get("text", ""))) for entry in entries]
        if updated == self._entries:
            return

        assert self._list_layout is not None
        desired_ids = {mid for mid, _ in updated}
        if self._editor is not None and self._editing_id not in desired_ids:
            self._teardown_editor()

        # 先摘掉出队行，前面的条目删除后，其余行已自然前移。仅真的换序才移动控件。
        retained = {}
        for pos, (row, (mid, text)) in enumerate(zip(self._rows(), self._entries), 1):
            if mid in desired_ids and mid not in retained:
                retained[mid] = row, pos, text
            else:
                self._list_layout.removeWidget(row)
                row.hide()
                row.deleteLater()

        for i, (mid, text) in enumerate(updated):
            old = retained.pop(mid, None)
            if old is None:
                row = self._build_row(entries[i], i + 1)
                self._style_row(row)
                self._list_layout.insertWidget(i, row)
                continue
            row, pos, previous = old
            current = self._list_layout.itemAt(i)
            if current is None or current.widget() is not row:
                self._list_layout.removeWidget(row)
                self._list_layout.insertWidget(i, row)
            if pos != i + 1:
                row.findChild(QLabel, "queueRowIndex").setText(str(i + 1))
            if previous != text:
                label = row.findChild(QLabel, "queueRowText")
                label.setText(summarize_entry_text(text))
                label.setToolTip(text)

        old_count = len(self._entries)
        self._entries = updated
        if old_count != len(updated):
            self._count_label.setText(f"{len(updated)} 条" if len(updated) > 1 else "")
            self._count_label.setVisible(len(updated) > 1)
            # 超过四条后列表高度封顶，托盘上的队列数仍需同步。
            if min(old_count, len(updated)) < self.MAX_VISIBLE_ROWS:
                self._scroll.setFixedHeight(self._list_height())
                self.updateGeometry()
            self.heightChanged.emit()

    def _teardown_editor(self):
        """拆除行内编辑器并还原文本 label（保留行控件，供增量复用）"""
        if self._editor is None:
            return
        editor = self._editor
        self._editor = None
        self._editing_id = None
        parent = editor.parentWidget()
        if parent is not None:
            layout = parent.layout()
            if layout is not None:
                layout.removeWidget(editor)
            label = parent.findChild(QLabel, "queueRowText")
            if label is not None:
                label.show()
        editor.hide()
        editor.deleteLater()
        if isinstance(editor, _MultilineEditor) and parent is not None:
            self._resize_editing_row(parent, self.ROW_H)

    def _resize_editing_row(self, row, height):
        row.setFixedHeight(height)
        target = self._list_height()
        if self._scroll.height() != target:
            self._scroll.setFixedHeight(target)
            self.updateGeometry()
            self.heightChanged.emit()

    def _build_row(self, entry: dict, index: int) -> QWidget:
        row = _QueueRow(self._list_container)
        row.setObjectName("queueRow")
        row.setFixedHeight(self.ROW_H)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(6, 0, 2, 0)
        layout.setSpacing(6)
        msg_id = str(entry.get("id", ""))
        raw_text = str(entry.get("text", ""))
        row.setProperty("msg_id", msg_id)

        # 序号列：替代旧版分隔线承担"条目结构"的表达
        index_label = QLabel(str(index), row)
        index_label.setObjectName("queueRowIndex")
        index_label.setFixedWidth(14)
        index_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        index_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(index_label)

        text_label = _ElidedLabel(summarize_entry_text(raw_text), row)
        text_label.setObjectName("queueRowText")
        text_label.setToolTip(raw_text)  # 覆盖 _ElidedLabel 自动设的摘要 tooltip，悬浮看完整原文
        layout.addWidget(text_label, stretch=1)

        # 插入：立即注入当前对话流（不停 worker）
        insert_btn = TransparentToolButton(get_icon("邮件-发送"), row)
        insert_btn.setFixedSize(self.BTN_SIZE, self.BTN_SIZE)
        insert_btn.setIconSize(QSize(15, 15))
        insert_btn.setToolTip("立即插入当前对话流（不打断智能体）")
        insert_btn.clicked.connect(lambda _=False, mid=msg_id: self.insertRequested.emit(mid))
        layout.addWidget(insert_btn)

        # 编辑：行内编辑待发送文本
        edit_btn = TransparentToolButton(get_icon("编辑"), row)
        edit_btn.setFixedSize(self.BTN_SIZE, self.BTN_SIZE)
        edit_btn.setIconSize(QSize(15, 15))
        edit_btn.setToolTip("编辑消息")
        edit_btn.clicked.connect(lambda _=False, r=row: self._begin_edit(r))
        layout.addWidget(edit_btn)

        # 删除：移出队列
        delete_btn = TransparentToolButton(get_icon("删除"), row)
        delete_btn.setFixedSize(self.BTN_SIZE, self.BTN_SIZE)
        delete_btn.setIconSize(QSize(15, 15))
        delete_btn.setToolTip("移出队列")
        delete_btn.clicked.connect(lambda _=False, mid=msg_id: self.removeRequested.emit(mid))
        layout.addWidget(delete_btn)
        return row

    # ───────────────────────────────────────────────────────────
    # 行内编辑
    # ───────────────────────────────────────────────────────────

    def _begin_edit(self, row: QWidget):
        """把该行文本切换为行内编辑器（回车/失焦保存，Esc 取消）

        文本与 msg_id 从行当前状态读取：行控件在 set_entries 中按 msg_id 复用，
        构建时捕获的文本会停留在首次入队内容（编辑保存后再次编辑回填旧文本）。
        """
        if self._editor is not None:
            return
        layout = row.layout()
        label = row.findChild(QLabel, "queueRowText")
        if not isinstance(layout, QHBoxLayout) or label is None or self._list_layout is None:
            return
        msg_id = str(row.property("msg_id") or "")
        current_text = label.toolTip() or label.text()
        if "\n" in current_text:
            editor = _MultilineEditor(current_text, row)
        else:
            editor = _QueueEditor(row)
            # 允许粘贴的大段原文完整回填，避免打开编辑器后被默认 32767 字符上限截断。
            editor.setMaxLength(2**31 - 1)
            editor.setText(current_text)
        editor.returnPressed.connect(lambda: self._commit_edit(editor))
        editor.installEventFilter(self)
        index = layout.indexOf(label)
        layout.insertWidget(index, editor, stretch=1)
        label.hide()
        self._editor = editor
        self._editing_id = msg_id
        if isinstance(editor, _MultilineEditor):
            self._resize_editing_row(row, editor.height())
        editor.show()
        editor.setFocus()
        editor.selectAll()
        if isinstance(editor, _MultilineEditor):
            # 先同步内容高度再定位。队尾位于视口底部时，旧滚动范围容不下展开后的编辑器。
            self._list_layout.activate()
            self._list_container.resize(self._list_container.width(), self._list_layout.minimumSize().height())
            layout.activate()
            self._scroll.ensureWidgetVisible(row, 0, self._list_layout.contentsMargins().bottom())
            editor.ensureCursorVisible()

    def _commit_edit(self, editor: _QueueEditor | _MultilineEditor):
        """保存编辑（回车 / 失焦）"""
        if editor is not self._editor:
            return
        new_text = editor.text()
        if "\n" not in new_text:
            new_text = new_text.strip()
        msg_id = self._editing_id or ""
        # 先拆编辑器还原行（行控件会被 set_entries 复用），再 emit
        self._teardown_editor()
        if new_text.strip():
            self.editRequested.emit(msg_id, new_text)

    def _cancel_edit(self):
        """编辑期间原文标签始终保留，取消只需重新显示。"""
        self._teardown_editor()

    def eventFilter(self, a0, a1):
        if a0 is self._editor and self._editor is not None:
            if isinstance(a1, QKeyEvent) and a1.type() == QEvent.Type.KeyPress and a1.key() == Qt.Key.Key_Escape:
                self._cancel_edit()
                return True
            if isinstance(a1, QFocusEvent) and a1.type() == QEvent.Type.FocusOut:
                # 打开右键菜单也会短暂失焦，等剪贴板操作真正结束后再提交。
                if a1.reason() == Qt.FocusReason.PopupFocusReason:
                    return False
                self._commit_edit(self._editor)
                return True
        return super().eventFilter(a0, a1)

    # ───────────────────────────────────────────────────────────
    # 显隐（由 CardManager 调用）
    # ───────────────────────────────────────────────────────────

    def show_card(self):
        """显示卡片（容器默认隐藏，显示动作自负责）"""
        self.setVisible(True)

    def hide_card(self):
        """隐藏卡片"""
        self.setVisible(False)
