# -*- coding: utf-8 -*-
"""卡片内嵌任务看板（InlineTodoPanel，system-core 插件）

由主程序内建面板迁入插件（``register_card_inline_panel(panel_id="todo")``），
挂载点为消息卡片气泡内（正文下方、页脚之前），数据投影由 ``todo_bridge``
按会话负责。三点差异：

1. **默认折叠**：卡片空间宝贵，常态只占「分隔条 + 进度条 + 进行中常驻条」；
   用户点击分隔条（或右侧折叠按钮）展开完整清单。
2. **展开全量**：列表不限高、不内滚，展开即完整展示全部待办。
3. **无任务整区隐藏**：会话无待办时不占任何高度（与旧实现一致）。

视觉与数据契约保持原样：分隔条（图标 + 标题 + 完成统计 + 折叠按钮）、
标题内的进度条、进行中置顶常驻条（折叠态仍可见）、行式任务清单（单行省略，
悬浮看全文）。新任务到达不强制展开，不打断用户的折叠意愿。

数据入口 ``update_todos(todos)``，接 todowrite 回传的列表
（``[{status, content, priority}, ...]``）。高度变化经 ``heightChanged``
上报宿主（MessageCard 据此做外层滚动锚定补偿）。
"""

import json
from time import perf_counter
from typing import Any, Dict, List, Optional

from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget

from drifox_zero.sdk import (
    Colors,
    DisclosureMotion,
    ElidedLabel,
    InlinePanelHeader,
    InlinePanelStyle as Style,
    LoopTimer,
    RotatingIcon,
    StatusDot,
    font_size_css,
    get_font_family_css,
)


class _TodoListLayout(QVBoxLayout):
    """外层按动画高度裁切，任务始终按完整清单的行距排列。"""

    def setGeometry(self, rect):
        extra = max(0, self.sizeHint().height() - rect.height())
        super().setGeometry(rect.adjusted(0, 0, 0, extra))


class InlineTodoPanel(QWidget):
    """任务看板：分隔条 + 进度条 + 进行中常驻条 + 行式清单。

    视觉取舍沿用旧实现：条目用**行式（无边框）**而非卡片堆叠——任务清单通常
    条目多，每条目加边框会形成密集的"框中框"，视觉噪声重。改为默认透明、
    hover 淡背景，靠左侧状态符号的颜色区分状态；全部条目单行省略
    （_ElidedLabel，悬浮看全文），长任务不再换行撑高、把"进行中"挤出可视区。
    """

    # 面板高度变化（折叠切换 / 任务增减）→ 宿主据此重算卡片高度与外层锚定
    heightChanged = pyqtSignal()

    _PRI_LABELS = {"high": "高", "medium": "中", "low": "低"}

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._collapsed = True  # 默认折叠（卡片内嵌场景）
        self._tabbed = False
        self._tab_count = ""
        # 仅保存实际参与显示的字段；进度变化不重建无关的行和旋转图标。
        self._running: list[tuple[str, str, str]] = []
        self._details: list[tuple[str, str, str]] = []
        self._row_timer = QTimer(self)
        self._row_timer.setSingleShot(True)
        self._row_timer.timeout.connect(self._continue_rows)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(1)

        # ── 头部：图标 + 标题 + 统计 + 折叠按钮 ──
        self._header = InlinePanelHeader("任务列表", "todo", self)
        self._header.clicked.connect(self._on_collapse_clicked)
        self._collapse_btn = self._header.disclosure
        layout.addWidget(self._header)

        # ── 进度条：细横条，显示完成比例 ──
        self._progress = QProgressBar(self)
        self._progress.setObjectName("taskProgressBar")
        self._progress.setFixedSize(36, 3)
        self._progress.setTextVisible(False)
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._header.add_accessory(self._progress)

        # ── 进行中常驻条：脱离列表置顶，折叠态也可见 ──
        self._running_wrap = QFrame(self)
        self._running_wrap.setObjectName("taskRunningWrap")
        self._running_layout = QVBoxLayout(self._running_wrap)
        self._running_layout.setContentsMargins(0, 0, 0, 0)
        self._running_layout.setSpacing(1)  # 与列表行距一致（支持多条 in_progress）
        self._running_wrap.hide()
        layout.addWidget(self._running_wrap)

        # ── 任务列表（展开态可见，全量展示不内滚）──
        # 刻意不用 QScrollArea：其 sizeHint() 依赖内部 widgetSize 缓存（仅在
        # widget resize 事件时刷新），动态增删行后返回滞后值甚至 0，宿主高度链
        # 会拿到错误面板高度 → 列表被裁切 + 外层滚动上界虚抬。全量展示不内滚，
        # 普通容器 + QVBoxLayout 的 sizeHint 永远实时准确。
        self._list_wrap = QWidget(self)
        self._list_wrap.setStyleSheet("background: transparent;")
        self._list_layout = _TodoListLayout(self._list_wrap)
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(1)  # 行式条目：紧凑行距
        # 不加尾部 stretch：它会让贴底聊天布局把剩余视口高度分给任务列表。
        self._list_wrap.setVisible(False)  # 默认折叠
        layout.addWidget(self._list_wrap)
        self._more = QPushButton(self)
        self._more.setCheckable(True)
        self._more.setCursor(Qt.PointingHandCursor)
        self._more.clicked.connect(self._toggle_more)
        self._more.hide()
        layout.addWidget(self._more, 0, Qt.AlignLeft)
        self._motion = DisclosureMotion(self._list_wrap, self._notify_height)
        self._motion.progressChanged.connect(self._collapse_btn.set_progress)

        self.hide()  # 无任务整区隐藏
        self.refresh_style()

    # ── 折叠 ──

    def inline_tab(self):
        if self._tab_count:
            return dict(title="任务", icon="todo", count=self._tab_count, summary=self._tab_count + " 已完成")

    def set_tabbed(self, tabbed):
        self._tabbed = tabbed
        self._header.setVisible(not tabbed)
        self.refresh_style()
        self._motion.set_expanded(tabbed or not self._collapsed, animate=False)
        self._fit_items()

    def _toggle_more(self):
        Style.style_more(self._more, self._more.isChecked())
        self._fit_items()
        self._notify_height()

    def _continue_rows(self):
        if self.isVisible():
            self._fit_items()
            self._motion.refresh_target()
            self._notify_height()

    def _fit_items(self):
        self._row_timer.stop()
        total = len(self._running) + len(self._details)
        if total <= 3 and self._more.isChecked():
            self._more.setChecked(False)
            Style.style_more(self._more, False)
        self._more.setVisible(self._tabbed and total > 3)
        if self._tabbed and total > 3:
            self._more.setText("收起任务" if self._more.isChecked() else f"展开其余 {total - 3} 项任务")
        # 合并面板只为前三项建行。独立面板保留常驻任务，大清单延迟到展开时再补齐。
        running, details = self._running, self._details
        if self._tabbed and not self._more.isChecked():
            running = running[:3]
            details = details[: 3 - len(running)]
        elif not self._tabbed and self._collapsed and len(details) > 12:
            details = details[:3]
        self._sync_rows(self._running_layout, running, pinned=True)
        self._sync_rows(self._list_layout, details, pinned=False)
        self._running_wrap.setVisible(bool(running))
        if self._tabbed:
            self._list_wrap.setVisible(bool(details))

    def is_collapsed(self) -> bool:
        return self._collapsed

    def _set_collapsed(self, collapsed: bool, animate: bool = False) -> None:
        """只收起清单；进行中常驻条始终保留。"""
        self._collapsed = collapsed
        if not self._tabbed:
            if not collapsed and len(self._details) > self._list_layout.count():
                self._fit_items()
            self._motion.set_expanded(not collapsed, animate=animate)
        self._header.set_expanded(not collapsed)

    def showEvent(self, event) -> None:
        """变为可见时补 emit：挂载/恢复可见导致的占高变化没有数据路径可 emit

        宿主（MessageCard._on_todo_panel_height_changed）用 `_todo_panel_height_cache`
        做增量记账，欠账后下一次数据 emit 会把历史差额全额虚报给外层
        （sb.setMaximum(+delta) 虚抬滚动上界且内容不变时不会被 Qt 覆盖 →
        滚到底仍可滚出一片空白）。在高度真实出现/恢复的瞬间对账。
        """
        super().showEvent(event)
        if self._running or self._details:
            self._fit_items()
        lay = self.layout()
        if lay is not None:
            lay.invalidate()  # 清 QBoxLayout sizeHint 缓存（滞后一拍的根源）
        self.updateGeometry()
        self.heightChanged.emit()

    def _on_collapse_clicked(self) -> None:
        if self._list_layout.count():
            self._set_collapsed(not self._collapsed, animate=True)

    def _notify_height(self) -> None:
        lay = self.layout()
        if lay is not None:
            lay.invalidate()  # 清 QBoxLayout sizeHint 缓存（滞后一拍的根源）
        self.updateGeometry()
        self.heightChanged.emit()

    # ── 数据 ──

    def _item_fields(self, t: Any) -> "tuple[str, str, str]":
        """单条任务数据归一化：(status, content, priority)，兜存量脏数据"""
        status = (t.get("status") or "pending") if isinstance(t, dict) else "pending"
        raw = (t.get("content") if isinstance(t, dict) else t) or ""
        # 兜存量脏数据：content 非 str 时 dict/list 转 JSON 文本（QLabel 只收 str）
        content = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
        priority = ((t.get("priority") or "medium") if isinstance(t, dict) else "medium") or "medium"
        return str(status), content, str(priority)

    def _sync_rows(self, layout, wanted, *, pinned):
        """按内容复用，重复任务各占一行；新增长尾分批加入，不阻塞点击。"""
        current = [layout.itemAt(i).widget()._task_fields for i in range(layout.count())]
        if current == wanted:
            return

        moved = {}
        for i in reversed(range(len(current))):
            fields = current[i]
            if i >= len(wanted) or fields != wanted[i]:
                moved.setdefault(fields, []).append(layout.takeAt(i).widget())

        parent = layout.parentWidget()
        deadline = perf_counter() + 0.003
        for i, fields in enumerate(wanted):
            if i < len(current) and fields == current[i]:
                continue
            if candidates := moved.get(fields):
                row = candidates.pop()
            else:
                row = self._make_item(*fields, parent, pinned=pinned)
            layout.insertWidget(i, row)
            if parent.isVisible():
                row.show()
            # 不在保留的行之间中断，避免临时错位。新推送会替换后续批次的数据。
            if len(wanted) > 12 and i >= max(5, len(current)) and i + 1 < len(wanted) and perf_counter() >= deadline:
                self._row_timer.start(0)
                break

        for unused in moved.values():
            for row in unused:
                row.hide()
                row.setParent(None)
                row.deleteLater()

    def update_todos(self, todos: List[Dict[str, Any]]) -> None:
        """只更新有变化的任务。隐藏的条目仍计入总数和完成进度。"""
        running, details = [], []
        for todo in todos or ():
            fields = self._item_fields(todo)
            (running if fields[0] == "in_progress" else details).append(fields)
        if running == self._running and details == self._details:
            return
        self._running, self._details = running, details
        done = sum(status == "completed" for status, _, _ in details)
        total = len(running) + len(details)
        self._tab_count = f"{done}/{total}" if total else ""
        self._header.set_extra(f"{done}/{total} 已完成" if total else "")
        self._progress.setValue(round(done * 100 / total) if total else 0)
        self._progress.setVisible(0 < done < total)
        self._fit_items()
        self.setVisible(bool(total))
        has_details = bool(details)
        self._collapse_btn.setVisible(has_details)
        self._header.setCursor(Qt.PointingHandCursor if has_details else Qt.ArrowCursor)
        self._header.set_expanded(not self._collapsed)
        if not self._collapsed and (not has_details or done == total):
            self._set_collapsed(True)
        if not has_details:
            self._header.setToolTip("")
        self._motion.refresh_target()

        self._notify_height()

    def _make_item(
        self, status: str, content: str, priority: str, parent: Optional[QWidget] = None, *, pinned: bool = False
    ) -> QFrame:
        """单条任务：左状态符号 + 中内容（单行省略），右侧不放任何标签

        进行中用主题色旋转图标，已完成弱化，待办用空心圆。
        优先级与全文合并进单一 tooltip（分设会弹两个气泡）。
        parent 缺省挂列表，进行中常驻条传自身容器。
        """
        frame = QFrame(parent or self._list_wrap)
        frame.setObjectName("taskItem")
        frame._task_fields = status, content, priority
        frame.setProperty("pinned", pinned)
        layout = QHBoxLayout(frame)
        Style.layout_row(layout)

        if status == "in_progress":
            # 进行中：子智能体运行中同款旋转 SVG 图标（QPainter 原地旋转，无抖动）
            mark_widget: QWidget = RotatingIcon(":/icons/执行中.svg", size=16, parent=frame)
            mark_widget.setObjectName("taskSpinner")
            # _RotatingIcon 无自驱动定时器，条目自带循环驱动。用 LoopTimer 门控：
            # 条目不可见（面板折叠 / 卡片离屏）或系统「减少动态效果」时自动跳过
            # 回调，不再在隐藏状态下空转重绘 SVG。80ms/32° 与子智能体悬浮框
            # 旋转参数一致（400°/s）；宿主取 mark_widget，条目销毁即自动停。
            _angle = 0

            def _spin_tick() -> None:
                nonlocal _angle
                _angle = (_angle + 32) % 360
                mark_widget.set_angle(_angle)

            spin_timer = LoopTimer(mark_widget, 80, _spin_tick)
            spin_timer.start()
            layout.addWidget(mark_widget)
        elif status == "completed":
            # ✓ 对勾保持字符形：非圆点，StatusDot 无对应形态
            mark_label = QLabel("✓", frame)
            mark_label.setObjectName("taskMark")
            mark_label.setFixedWidth(16)
            mark_label.setAlignment(Qt.AlignCenter)
            layout.addWidget(mark_label)
        else:
            # pending：通用 StatusDot 矢量圆点，颜色按优先级分档
            dot = StatusDot(10, color=self._pri_dot_color(priority), hollow=True, parent=frame)
            dot.setObjectName("taskDot")
            dot.setToolTip(f"优先级：{self._PRI_LABELS.get(priority, '中')}")
            Style.layout_row(layout, 10)
            layout.addWidget(dot)
            layout.setAlignment(dot, Qt.AlignVCenter)

        # 单行省略（_ElidedLabel 随宽度自动重算）：任务清单的价值是看进度而非读全文
        content_label = ElidedLabel(content, frame, elide_mode=Qt.ElideRight)
        content_label.setObjectName("taskContent")
        # 单一 tooltip：优先级 + 全文合一（优先级设 frame、全文设 label 会先后弹两个气泡）
        content_label.setToolTip(f"优先级：{self._PRI_LABELS.get(priority, '中')}\n{content}")
        layout.addWidget(content_label, 1)

        frame.setProperty("status", status)
        frame.setProperty("priority", priority)
        self._apply_item_style(frame)
        return frame

    def _pri_dot_color(self, priority: str) -> str:
        """pending 圆点按优先级分色（高=红 / 中=蓝 / 低=灰）

        运行时取 Colors 语义色：Colors.refresh() 动态改类属性，import 时固化到
        dict 会拿到主题刷新前的旧值（亮暗切换后不跟变）。
        """
        return {
            "high": Colors.ERROR,
            "medium": Colors.INFO,
            "low": Colors.TEXT_MUTED,
        }.get(priority or "medium", Colors.TEXT_MUTED)

    def _apply_item_style(self, frame: QFrame) -> None:
        """应用条目样式（行式：默认透明，hover 淡背景；靠状态符号着色）"""
        status = frame.property("status") or "pending"
        spinner = frame.findChild(RotatingIcon, "taskSpinner")
        if spinner is not None:
            spinner.set_tint(Colors.TEXT_ACCENT)

        # pending 圆点：主题切换（refresh_style 重入）后颜色随语义色刷新
        dot = frame.findChild(StatusDot, "taskDot")
        if dot is not None:
            dot.set_color(
                Colors.TEXT_MUTED if self._tabbed else self._pri_dot_color(frame.property("priority") or "medium")
            )

        frame.setStyleSheet(Style.row_css("taskItem"))

        mark_label = frame.findChild(QLabel, "taskMark")
        if mark_label is not None:
            mark_label.setStyleSheet(
                f"color: {Colors.SUCCESS}; background: transparent; font-weight: 500;"
                f" {get_font_family_css()} {font_size_css(13)};"
            )

        content_label = frame.findChild(QLabel, "taskContent")
        if content_label is not None:
            content_label.setStyleSheet(
                Style.text_css() + (f"color: {Colors.TEXT_MUTED};" if status == "completed" else "")
            )

    def refresh_style(self) -> None:
        """主题刷新（宿主在主题切换时调用）"""
        self._header.refresh_style()
        Style.style_more(self._more, self._more.isChecked())
        self._running_wrap.setStyleSheet("QFrame#taskRunningWrap { background: transparent; border: none; }")
        self._progress.setStyleSheet(
            "QProgressBar#taskProgressBar {"
            f" background: {Colors.BORDER};"
            " border: none;"
            " border-radius: 2px;"
            " }"
            "QProgressBar#taskProgressBar::chunk {"
            f" background: {Colors.TEXT_ACCENT};"
            " border-radius: 2px;"
            " }"
        )
        for lay in (self._running_layout, self._list_layout):
            for i in range(lay.count()):
                w = lay.itemAt(i).widget()
                if isinstance(w, QFrame) and w.objectName() == "taskItem":
                    self._apply_item_style(w)
