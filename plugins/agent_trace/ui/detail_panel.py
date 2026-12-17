# -*- coding: utf-8 -*-
"""按消息类型呈现正文、思考、结构化字段、工具参数与执行统计。"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from PyQt5.QtCore import QTimer, QRect, QRectF, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QPainter, QPen
from qfluentwidgets import SmoothScrollDelegate
from PyQt5.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .field_inspector import FieldInspector
from .inspector_tabs import InspectorTabs
from .trace_models import (
    EntryKind,
    ThemePalette,
    TraceRecord,
    format_duration,
    format_tokens,
    kind_color,
    pretty_json,
    with_alpha,
)
from .turn_list_widget import unified_scrollbar

# tab key → 页面实例槽位
_SLOT_OF_TAB = {
    "system": "text",
    "content": "text",
    "preview": "text",
    "thinking": "text",
    "request": "request",
    "response": "response",
    "fields": "fields",
    "tools": "tools",
    "timing": "kv",
}

_TABS_BY_KIND = {
    EntryKind.SYSTEM: (("system", "系统提示"), ("tools", "当前工具")),
    EntryKind.TOOL: (("response", "结果"), ("request", "入参"), ("fields", "字段"), ("timing", "耗时")),
    EntryKind.ASSISTANT: (("preview", "正文"), ("fields", "字段"), ("timing", "统计")),
    EntryKind.USER: (("content", "正文"), ("fields", "字段")),
    EntryKind.CONTEXT: (("content", "正文"), ("fields", "字段")),
}

# 详情正文是否对 JSON 用等宽字体。
# ⚠️ 默认 False —— 用户明确要求「全部应用系统字体」；改成 True 即恢复
# 「JSON/代码区等宽、自然语言系统字体」的混合策略。
_MONO_FOR_JSON = False


class _KVPage(QScrollArea):
    """键值面板（Headers / Timing 共用）— 顶部可挂一条自绘时间条。"""

    def __init__(self, parent: QWidget = None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self._pal = ThemePalette()
        self._base_px = 13
        self._rows: List[Tuple[QWidget, QLabel, QLabel]] = []
        self._bar: Optional["_TimingBar"] = None

        body = QWidget()
        self._body = body
        self._layout = QVBoxLayout(body)
        # 键值面板向上贴齐（顶部 8px，与文本页的 padding-top 一致）
        self._layout.setContentsMargins(16, 8, 16, 12)
        self._layout.setSpacing(0)
        self._layout.addStretch(1)
        self.setWidget(body)
        # 上次填充签名：recordsUpdated 高频触发 set_rows，内容没变就跳过，
        # 否则行 widget 重建会把 QScrollArea 滚动位置打回顶部。
        self._last_sig: Optional[Tuple[Tuple[Tuple[str, str], ...], Optional[Tuple[float, float, float]]]] = None

    def set_palette(self, pal: ThemePalette, base_px: int) -> None:
        self._pal = pal
        self._base_px = base_px
        self._apply_theme()

    def set_rows(self, rows: List[Tuple[str, str]], timing: Optional[Tuple[float, float, float]] = None) -> None:
        """填充键值行；``timing`` = (start_rel_ms, duration_ms, total_ms) 时显示时间条。"""
        sig = (tuple(rows), timing)
        if sig == self._last_sig:
            return  # 内容没变 → 不重建（保持滚动位置，修「刷新即置顶」）
        self._last_sig = sig
        self._clear_rows()
        if timing is not None:
            self._bar = _TimingBar(self._body)
            self._bar.set_palette(self._pal, self._base_px)
            self._bar.set_timing(*timing)
            self._layout.insertWidget(0, self._bar)
            self._layout.insertSpacing(1, 10)
        for key, val in rows:
            row = QWidget(self._body)
            rl = QHBoxLayout(row)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(12)
            k = QLabel(key, row)
            k.setFixedWidth(92)
            k.setAlignment(Qt.AlignTop | Qt.AlignLeft)
            v = QLabel(val or "-", row)
            v.setWordWrap(True)
            v.setTextInteractionFlags(Qt.TextSelectableByMouse)
            rl.addWidget(k, 0, Qt.AlignTop)
            rl.addWidget(v, 1)
            # ⚠️ 行必须插到 stretch **之前**（stretch 恒在末位兜底）：
            # 直接 addWidget 会排到 stretch 后面，整块内容被推到底部
            # （「Timing 页内容贴底、上面一大片空白」的根因）。
            at = max(0, self._layout.count() - 1)
            self._layout.insertWidget(at, row)
            self._layout.insertSpacing(at + 1, 6)
            self._rows.append((row, k, v))
        self._apply_theme()

    def _clear_rows(self) -> None:
        # ⚠️ 只删顶层行 widget：k/v 是它的子对象，会随父一起析构；
        # 再逐个 deleteLater 会触发双重删除。
        for row, _k, _v in self._rows:
            self._layout.removeWidget(row)
            row.setParent(None)
            row.deleteLater()
        self._rows = []
        if self._bar is not None:
            self._layout.removeWidget(self._bar)
            self._bar.setParent(None)
            self._bar.deleteLater()
            self._bar = None
        while self._layout.count():
            item = self._layout.takeAt(0)
            if item.spacerItem() is not None:
                continue
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self._layout.addStretch(1)

    def _apply_theme(self) -> None:
        pal = self._pal
        fs = max(9, self._base_px - 1)
        ui = pal.font_family
        self.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QWidget { background: transparent; }" + (unified_scrollbar(8) or "")
        )
        for _row, k, v in self._rows:
            k.setStyleSheet(f"color: {pal.q('text_muted')}; font-family: '{ui}'; font-size: {fs}px; padding: 2px 0;")
            v.setStyleSheet(f"color: {pal.q('text')}; font-family: '{ui}'; font-size: {fs}px; padding: 2px 0;")
        if self._bar is not None:
            self._bar.set_palette(pal, self._base_px)


class _TimingBar(QWidget):
    """相对整段会话的时间条（对齐 DevTools Timing 的可视化条）。"""

    def __init__(self, parent: QWidget = None) -> None:
        super().__init__(parent)
        self._pal = ThemePalette()
        self._base_px = 13
        self._offset = 0.0
        self._dur = 0.0
        self._total = 1.0
        self.setFixedHeight(34)

    def set_palette(self, pal: ThemePalette, base_px: int) -> None:
        self._pal = pal
        self._base_px = base_px
        self.update()

    def set_timing(self, offset_ms: float, duration_ms: float, total_ms: float) -> None:
        self._offset = max(0.0, offset_ms)
        self._dur = max(0.0, duration_ms)
        self._total = max(1.0, total_ms)
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.Antialiasing, True)
            pal = self._pal
            track = QRect(0, 14, self.width(), 10)
            p.setPen(Qt.NoPen)
            p.setBrush(pal.track)
            p.drawRoundedRect(QRectF(track), 3, 3)
            a = min(1.0, self._offset / self._total)
            b = min(1.0, (self._offset + max(self._dur, 8)) / self._total)
            x0 = track.x() + a * track.width()
            w = max(4.0, (b - a) * track.width())
            p.setBrush(with_alpha(QColor(pal.accent), 220))
            p.drawRoundedRect(QRectF(x0, track.y(), w, track.height()), 3, 3)
            f = QFont(pal.mono_family)
            f.setPixelSize(max(9, self._base_px - 2))
            p.setFont(f)
            p.setPen(QColor(pal.text_muted))
            p.drawText(
                QRect(0, 0, self.width(), 12), Qt.AlignLeft | Qt.AlignVCenter, format_duration(int(self._offset))
            )
            p.drawText(QRect(0, 0, self.width(), 12), Qt.AlignRight | Qt.AlignVCenter, format_duration(int(self._dur)))
        finally:
            p.end()


class _ToolsPage(QWidget):
    """Tools Schema：左侧工具目录 + 右侧 JSON schema（避免一坨几千行 JSON）。"""

    def __init__(self, parent: QWidget = None) -> None:
        super().__init__(parent)
        self._pal = ThemePalette()
        self._base_px = 13
        self._items: List[Dict[str, Any]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        head = QFrame(self)
        head.setFixedHeight(28)
        hl = QHBoxLayout(head)
        hl.setContentsMargins(16, 0, 16, 0)
        self._count = QLabel("0 个工具", head)
        hl.addWidget(self._count)
        hl.addStretch(1)
        self._summary = QLabel("", head)
        hl.addWidget(self._summary)
        root.addWidget(head)

        split = QSplitter(Qt.Horizontal, self)
        split.setHandleWidth(2)
        split.setChildrenCollapsible(False)
        self._list = QListWidget(split)
        self._list.setFrameShape(QFrame.NoFrame)
        self._list.setUniformItemSizes(True)
        self._list.currentRowChanged.connect(self._on_row)
        SmoothScrollDelegate(self._list)  # 平滑滚动（与主程序同款引擎）
        self._json = QPlainTextEdit(split)
        self._json.setReadOnly(True)
        self._json.setFrameShape(QFrame.NoFrame)
        self._json.setLineWrapMode(QPlainTextEdit.NoWrap)
        self._json.setUndoRedoEnabled(False)
        self._json.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        SmoothScrollDelegate(self._json)  # 平滑滚动（含横向，NoWrap JSON）
        split.addWidget(self._list)
        split.addWidget(self._json)
        split.setSizes([220, 380])
        root.addWidget(split, 1)

    # ── 数据 ──

    def set_schemas(self, schemas: List[Dict[str, Any]]) -> None:
        items: List[Dict[str, Any]] = []
        for sc in schemas or []:
            fn = sc.get("function") if isinstance(sc, dict) else None
            if not isinstance(fn, dict):
                fn = sc if isinstance(sc, dict) else {}
            name = fn.get("name") or sc.get("name") or "(匿名)"
            items.append(
                {
                    "name": str(name),
                    "description": str(fn.get("description") or "").strip(),
                    "schema": fn,
                    "params": len((fn.get("parameters") or {}).get("properties") or {}),
                }
            )
        items.sort(key=lambda d: d["name"])
        self._items = items
        self._list.clear()
        for it in items:
            li = QListWidgetItem(it["name"])
            li.setToolTip(it["description"] or it["name"])
            self._list.addItem(li)
        total_params = sum(i["params"] for i in items)
        self._count.setText(f"{len(items)} 个工具")
        self._summary.setText(f"共 {total_params} 个参数" if items else "")
        if items:
            self._list.setCurrentRow(0)
        else:
            self._json.setPlainText("（当前没有可用工具）")

    def set_palette(self, pal: ThemePalette, base_px: int) -> None:
        self._pal = pal
        self._base_px = base_px
        self._apply_theme()

    def _on_row(self, row: int) -> None:
        if 0 <= row < len(self._items):
            it = self._items[row]
            head = f"// {it['name']}" + (f" — {it['description']}" if it["description"] else "")
            body = json.dumps(it["schema"], ensure_ascii=False, indent=2)
            self._json.setPlainText(f"{head}\n\n{body}")

    def _apply_theme(self) -> None:
        pal = self._pal
        fs = max(9, self._base_px)
        small = max(9, self._base_px - 2)
        self.setStyleSheet("QWidget { background: transparent; }")
        self._count.setStyleSheet(
            f"color: {pal.q('text_muted')}; font-family: '{pal.font_family}'; font-size: {small}px;"
        )
        self._summary.setStyleSheet(
            f"color: {pal.q('text_muted')}; font-family: '{pal.font_family}'; font-size: {small}px;"
        )
        self._list.setStyleSheet(
            "QListWidget { background: transparent; border: none; outline: none; color: %s;"
            " font-family: '%s'; font-size: %dpx; }"
            "QListWidget::item { padding: 5px 12px; border-radius: 4px; }"
            "QListWidget::item:hover { background: %s; }"
            "QListWidget::item:selected { background: %s; color: %s; }"
            % (
                pal.q("text"),
                pal.font_family,
                small + 1,
                pal.q("line", 26),
                pal.q("selected_bg"),
                pal.q("text"),
            )
            + (unified_scrollbar(8) or "")
        )
        self._json.setStyleSheet(
            f"QPlainTextEdit {{ background: transparent; color: {pal.q('text')}; border: none;"
            f" font-family: '{pal.mono_family if _MONO_FOR_JSON else pal.font_family}';"
            f" font-size: {fs - 1}px; padding: 8px 16px; }}" + (unified_scrollbar(8) or "")
        )


class DetailPanel(QWidget):
    """右侧详情面板。"""

    dismissRequested = pyqtSignal()  # 点击 × → 清除选中
    # 点标题里的 Turn 徽章 → 只看该轮（0 = 清除）
    turnFilterRequested = pyqtSignal(int)
    toolsRequested = pyqtSignal()

    def __init__(self, parent: QWidget = None) -> None:
        super().__init__(parent)
        self._records: List[TraceRecord] = []
        self._current_idx: Optional[int] = None
        self._pal = ThemePalette()
        self._base_px = 13
        self._tabs: Tuple[Tuple[str, str], ...] = ()
        self._tab_keys: List[str] = []
        self._active_tab = ""
        self._rebuilding = False
        self._tools_schemas: List[Dict[str, Any]] = []
        self._bounds = (0.0, 1.0)
        self._build_ui()

    # ──────────────────── 搭建 ────────────────────

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        self.setObjectName("traceDetails")
        self.setAttribute(Qt.WA_StyledBackground)
        outer.setContentsMargins(1, 1, 1, 5)
        outer.setSpacing(0)

        # 标题行：徽章 + 标题 + 状态/时长 + ×
        self._title_bar = QFrame(self)
        self._title_bar.setObjectName("agentTraceDetailTitle")
        self._title_bar.setFixedHeight(64)
        title = QVBoxLayout(self._title_bar)
        # 内容向上贴齐：上边距 6、行间距 1（旧版 52px 高 + 6/2 留白看起来"浮在中间"）
        title.setContentsMargins(14, 9, 8, 7)
        title.setSpacing(1)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self._badge = QLabel("----", self._title_bar)
        self._badge.setAlignment(Qt.AlignCenter)
        self._badge.setFixedHeight(18)
        self._badge.setMinimumWidth(72)
        row1.addWidget(self._badge, 0, Qt.AlignVCenter)
        # 可点 Turn 徽章（点它 = 列表切到只看该轮）
        self._turn_chip = _ClickLabel(self._title_bar)
        self._turn_chip.setFixedHeight(18)
        self._turn_chip.hide()
        self._turn_chip.clicked.connect(self._on_turn_chip)
        row1.addWidget(self._turn_chip, 0, Qt.AlignVCenter)
        self._title_label = QLabel("未选中条目", self._title_bar)
        row1.addWidget(self._title_label, 1)
        self._close_btn = _CloseButton(self._title_bar)
        self._close_btn.clicked.connect(self.dismissRequested.emit)
        row1.addWidget(self._close_btn, 0, Qt.AlignVCenter)
        title.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setContentsMargins(0, 0, 0, 0)
        row2.setSpacing(0)
        self._meta_label = QLabel("", self._title_bar)
        row2.addWidget(self._meta_label, 1)
        title.addLayout(row2)
        outer.addWidget(self._title_bar)

        # tabs
        self._segmented = InspectorTabs(self)
        self._segmented.currentChanged.connect(lambda i: self._on_tab_changed(self._segmented.tabData(i)) if i >= 0 else None)
        outer.addWidget(self._segmented)

        self._stack = QStackedWidget(self)
        outer.addWidget(self._stack, 1)

        # 懒构造：request/response/raw 三个 QPlainTextEdit 首次切到对应 tab 才建。
        # QText 控件群首次实例化成本高（实测 list+detail 段 ~0.9s 的大头），
        # 详情默认不展开，四页大多用不上。_page_text 是默认页（首帧渲染依赖）保持同步。
        self._page_text = self._build_text_page(wrap=True)
        self._page_request: Optional[QPlainTextEdit] = None
        self._page_response: Optional[QPlainTextEdit] = None
        self._page_tools = _ToolsPage(self)
        self._page_kv = _KVPage(self)
        self._slots: Dict[str, Optional[QWidget]] = {
            "text": self._page_text,
            "request": None,
            "response": None,
            "fields": None,
            "tools": self._page_tools,
            "kv": self._page_kv,
        }
        for w in self._slots.values():
            if w is not None:
                self._stack.addWidget(w)

        self._apply_idle()

    def _ensure_slot_page(self, slot: str):
        """懒取 tab 页：request/response/raw 首次访问才构造并入栈。"""
        page = self._slots.get(slot)
        if page is not None:
            return page
        if slot == "fields":
            page = FieldInspector(self)
            page.set_palette(self._pal)
            self._slots[slot] = page
            self._stack.addWidget(page)
            return page
        if slot not in ("request", "response"):
            return None
        page = self._build_text_page(wrap=True)
        self._slots[slot] = page
        setattr(self, f"_page_{slot}", page)
        self._stack.addWidget(page)
        page.setStyleSheet(self._edit_qss(page))  # 补应用当前主题（构造晚于 set_palette）
        return page

    def _build_text_page(self, wrap: bool) -> QPlainTextEdit:
        edit = QPlainTextEdit()
        edit.setReadOnly(True)
        edit.setFrameShape(QFrame.NoFrame)
        edit.setLineWrapMode(QPlainTextEdit.WidgetWidth if wrap else QPlainTextEdit.NoWrap)
        edit.setUndoRedoEnabled(False)
        edit.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        SmoothScrollDelegate(edit)  # 平滑滚动（与主程序同款引擎）
        return edit

    # ──────────────────── 公开 API ────────────────────

    def set_records(self, records: List[TraceRecord]) -> None:
        idx = self._current_idx
        previous = self._records[idx] if idx is not None and idx < len(self._records) else None
        self._records = records
        if idx is None or (idx < len(records) and previous is records[idx] and self._active_tab != "timing"):
            return
        if self._current_idx is not None and self._current_idx >= len(self._records):
            self._current_idx = None
            self._apply_idle()
        else:
            self._refresh_current()

    def select_from(self, records: List[TraceRecord], idx: int) -> None:
        self._records = records
        self.select(idx)

    def select(self, idx: Optional[int]) -> None:
        self._current_idx = idx
        self._refresh_current()

    @property
    def current_idx(self) -> Optional[int]:
        return self._current_idx

    def clear(self) -> None:
        self._records = []
        self._current_idx = None
        self._apply_idle()

    def set_tools_schema(self, schemas: List[Dict[str, Any]]) -> None:
        """注入当前可用工具的 function schema（SYSTEM → Tools Schema tab）。"""
        if self._tools_schemas != schemas:
            self._tools_schemas = list(schemas or [])
            self._page_tools.set_schemas(self._tools_schemas)

    def set_bounds(self, t0: float, t1: float) -> None:
        """会话时间边界（Timing tab 的相对位置条）。"""
        self._bounds = (t0, t1 if t1 > t0 else t0 + 1.0)

    def set_colors(self, colors: dict, is_dark: bool = True) -> None:
        if not colors:
            return
        self._pal = ThemePalette.from_theme(colors, is_dark, mono_family=self._pal.mono_family)
        self._apply_theme()
        self._refresh_current()

    def set_palette(self, pal: ThemePalette) -> None:
        self._pal = pal
        self._apply_theme()
        self._refresh_current()

    def _apply_font(self, font: QFont) -> None:
        px = font.pixelSize()
        if px <= 0:
            ptf = font.pointSizeF()
            px = int(round(ptf * 4 / 3)) if ptf > 0 else 13
        self._base_px = max(10, min(24, px))
        fam = font.family()
        if fam:
            self._pal.font_family = fam
        self._apply_theme()
        self._refresh_current()
    # ──────────────────── 主题 ────────────────────

    def _apply_theme(self) -> None:
        pal = self._pal
        fs = max(9, self._base_px - 1)
        ui = pal.font_family  # 一律系统 UI 字体（_MONO_FOR_JSON 时才对 JSON 用等宽）
        self._segmented.set_palette(pal)
        self._title_bar.setStyleSheet(
            f"QFrame#agentTraceDetailTitle {{ background: transparent; border-bottom: 1px solid {pal.q('border')}; }}"
        )
        self._close_btn.set_palette(pal)
        self._turn_chip.set_palette(pal)
        self._title_label.setStyleSheet(f"color: {pal.q('text')}; font-size: {self._base_px + 2}px; font-weight: 600;")
        self._meta_label.setStyleSheet(f"color: {pal.q('text_muted')}; font-family: '{ui}'; font-size: {fs}px;")
        for edit in self._existing_text_pages():
            # 正文一律**系统 UI 字体**；padding-top 8 → 与标题栏、键值面板「向上贴齐」
            edit.setStyleSheet(self._edit_qss(edit))
        self._page_tools.set_palette(pal, self._base_px)
        self._page_kv.set_palette(pal, self._base_px)
        if self._slots.get("fields") is not None:
            self._slots["fields"].set_palette(pal)
        self._badge.setStyleSheet(self._badge_qss(QColor("#888888")))
        self._refresh_badge()

    def _existing_text_pages(self):
        """已建的全部文本页（懒页未建的不在列，主题刷新只刷现存控件）。"""
        pages = [self._page_text]
        for slot in ("request", "response"):
            page = self._slots.get(slot)
            if page is not None:
                pages.append(page)
        return pages

    def _edit_qss(self, edit: QPlainTextEdit) -> str:
        """正文编辑框 QSS：系统 UI 字体（JSON 可选等宽，见 ``_MONO_FOR_JSON``）。"""
        pal = self._pal
        fs = max(9, self._base_px - 1)
        if _MONO_FOR_JSON:
            head = (edit.toPlainText() or "").lstrip()[:1]
            fam = pal.mono_family if head in "{[" else pal.font_family
        else:
            fam = pal.font_family
        return (
            f"QPlainTextEdit {{ background: transparent; color: {pal.q('text')}; border: none;"
            f" font-family: '{fam}'; font-size: {fs + 1}px; padding: 8px 16px; }}" + (unified_scrollbar(8) or "")
        )

    def _set_content(self, edit: QPlainTextEdit, text: str) -> None:
        """填正文 + 同步字体（内容类型变了字体可能要换）。

        ⚠️ 内容没变就跳过 setPlainText：QPlainTextEdit.setPlainText 会把滚动
        位置打回顶部。recordsUpdated（timing 回填）在会话进行中高频触发，
        无条件重设会让用户正在看的详情「每秒被置顶一次」。
        内容真变化时也尽力恢复原滚动值（新文档更短时由滚动条自行 clamp）。
        """
        text = text or ""
        if edit.toPlainText() == text:
            return
        bar = edit.verticalScrollBar()
        pos = bar.value()
        edit.setPlainText(text)
        QTimer.singleShot(0, lambda: bar.setValue(min(pos, bar.maximum())))
        if _MONO_FOR_JSON:
            edit.setStyleSheet(self._edit_qss(edit))

    def _badge_qss(self, color: QColor) -> str:
        pal = self._pal
        fs = max(9, self._base_px - 3)
        return (
            "QLabel {"
            f" color: {(color if pal.is_dark else color.darker(175)).name()};"
            f" background-color: rgba({color.red()},{color.green()},{color.blue()},0.14);"
            " border-radius: 3px; padding: 0 8px;"
            f" font-family: '{pal.mono_family}'; font-size: {fs}px; font-weight: 700; letter-spacing: 0.5px;"
            "}"
        )

    # ──────────────────── 刷新 ────────────────────

    def _on_tab_changed(self, key: str) -> None:
        if self._rebuilding or not key:
            return
        self._active_tab = key
        slot = _SLOT_OF_TAB.get(key)
        if slot is not None:
            self._stack.setCurrentWidget(self._ensure_slot_page(slot))
        self._fill_active_tab()

    def _rebuild_tabs(self, tabs: Tuple[Tuple[str, str], ...]) -> None:
        if tabs == self._tabs:
            return
        self._tabs = tabs
        self._rebuilding = True
        try:
            while self._segmented.count():
                self._segmented.removeTab(0)
            for key, title in tabs:
                self._segmented.setTabData(self._segmented.addTab(title), key)
        finally:
            self._rebuilding = False
        self._tab_keys = [k for k, _t in tabs]

    def _fill_active_tab(self) -> None:
        """把当前记录的内容填进激活 tab 对应的页面。"""
        if self._current_idx is None or self._current_idx >= len(self._records):
            return
        rec = self._records[self._current_idx]
        key = self._active_tab

        if key == "system":
            self._set_content(self._page_text, rec.raw or "（当前会话没有系统提示词）")
        elif key in ("content", "preview"):
            self._set_content(self._page_text, rec.raw or "（空）")
        elif key == "thinking":
            # DeepSeek V4 / GLM-5 等思维链：worker 落盘在 msg["reasoning_content"]，
            # collector 投影时搬进 meta["reasoning"]；轻量消息（已剥离）走 loader 懒读。
            reasoning = self._reasoning_text(rec).strip()
            self._set_content(self._page_text, reasoning or "（空）")
        elif key == "request":
            self._set_content(self._ensure_slot_page("request"), self._tool_request(rec))
        elif key == "response":
            self._set_content(self._ensure_slot_page("response"), self._tool_response(rec))
        elif key == "fields":
            self._ensure_slot_page("fields").set_fields(rec.message, f"messages[{rec.meta['msg_index']}]")
        elif key == "tools":
            self.toolsRequested.emit()
        elif key == "timing":
            self._page_kv.set_rows(self._timing_rows(rec), timing=self._timing(rec))

    def _refresh_current(self) -> None:
        if not self._records or self._current_idx is None or self._current_idx >= len(self._records):
            self._apply_idle()
            return
        rec = self._records[self._current_idx]

        # ASSISTANT 带思维链 → 在 Preview 后插入 Thinking tab（没 reasoning 不占位）
        tabs = list(_TABS_BY_KIND.get(rec.kind, _TABS_BY_KIND[EntryKind.USER]))
        # 全文只读一次：tab 插入判断与标题栏字符统计共用（loader 走存储 IO）
        reasoning_text = self._reasoning_text(rec)
        has_reasoning = bool(reasoning_text.strip())
        if rec.kind == EntryKind.ASSISTANT and has_reasoning:
            tabs.insert(1, ("thinking", "思考"))
        if rec.kind == EntryKind.SYSTEM and rec.message is not None:
            tabs.insert(1, ("fields", "字段"))
        if rec.kind == EntryKind.ASSISTANT and not rec.raw.strip() and rec.message is not None:
            tabs = [tab for tab in tabs if tab[0] != "preview"]
        if rec.kind == EntryKind.TOOL and "arguments" not in rec.meta:
            tabs = [tab for tab in tabs if tab[0] != "request"]
        if rec.message is None:
            tabs = [tab for tab in tabs if tab[0] != "fields"]
        self._rebuild_tabs(tuple(tabs))
        # 切换条目类型后原 tab 可能不存在 → 回落到第一个 tab。
        # ⚠️ clear() 会把 currentRouteKey 置空但不发信号，所以**每次重建后都要
        # 显式 setCurrentItem**，否则 segmented 无高亮而 stack 仍停在旧页面。
        if self._active_tab not in self._tab_keys:
            self._active_tab = self._tab_keys[0]
        self._rebuilding = True
        try:
            self._segmented.setCurrentIndex(self._tab_keys.index(self._active_tab))
        finally:
            self._rebuilding = False
        slot = _SLOT_OF_TAB.get(self._active_tab)
        if slot is not None:
            self._stack.setCurrentWidget(self._ensure_slot_page(slot))

        self._refresh_badge()
        self._turn_chip.set_turn(rec.turn_no)
        self._title_label.setText(rec.meta.get("model") or rec.label)
        bits = [rec.status] if rec.is_error or rec.is_pending else []
        if rec.duration_ms > 0:
            bits.append(format_duration(rec.duration_ms))
        if rec.start_ts > 0:
            bits.append(rec.absolute_time)
        # 工具调用 / hook 注入类消息本来就没有正文 —— 显示「0 字符」是噪音，
        # 换成 token 数（真正占用上下文的量）。
        # 字符数 = 正文 + 思考内容（思维链也是模型输出的一部分）。
        if (rec.raw or "").strip() or reasoning_text.strip():
            bits.append(f"{len(rec.raw or '') + len(reasoning_text):,} 字符")
        elif rec.tokens > 0:
            bits.append(f"{format_tokens(rec.tokens)} tok")
        self._meta_label.setText("  ·  ".join(bits))
        self._fill_active_tab()

    def _on_turn_chip(self) -> None:
        """点标题里的 Turn 徽章 → 请求列表只看该轮。"""
        idx = self._current_idx
        if idx is None or idx >= len(self._records):
            return
        rec = self._records[idx]
        if rec.turn_no > 0:
            self.turnFilterRequested.emit(rec.turn_no)

    def _refresh_badge(self) -> None:
        if self._current_idx is None or self._current_idx >= len(self._records):
            self._badge.setText("----")
            self._badge.setStyleSheet(self._badge_qss(QColor("#888888")))
            return
        rec = self._records[self._current_idx]
        color = self._pal.danger if rec.is_error else kind_color(rec.kind)
        self._badge.setText(rec.kind.label)
        self._badge.setStyleSheet(self._badge_qss(color))

    def _apply_idle(self) -> None:
        self._rebuild_tabs(_TABS_BY_KIND[EntryKind.USER])
        self._active_tab = "content"
        self._rebuilding = True
        try:
            self._segmented.setCurrentIndex(0)
        finally:
            self._rebuilding = False
        self._stack.setCurrentWidget(self._page_text)
        self._badge.setText("----")
        self._badge.setStyleSheet(self._badge_qss(QColor("#888888")))
        self._turn_chip.hide()
        self._title_label.setText("未选中条目")
        self._meta_label.setText("点击左侧任意条目查看完整内容")
        for edit in self._existing_text_pages():
            self._set_content(edit, "")
        if self._slots.get("fields") is not None:
            self._slots["fields"].set_fields(None, "")
        self._page_kv.set_rows([])

    # ──────────────────── 内容拼装 ────────────────────

    @staticmethod
    def _tool_request(rec: TraceRecord) -> str:
        args = rec.meta.get("arguments") or ""
        if args:
            return pretty_json(args)
        # 入参为空：区分「占位（流式还没接收完）」和「真的没有参数」
        if rec.meta.get("args_placeholder"):
            return "（参数仍在接收中，尚未拿到完整入参）"
        return "（该工具调用没有入参）"

    @staticmethod
    def _tool_response(rec: TraceRecord) -> str:
        result = rec.meta.get("result")
        if result:
            return pretty_json(str(result))
        raw = rec.raw or ""
        if "\n\n── result ──\n" in raw:
            return pretty_json(raw.split("\n\n── result ──\n", 1)[1])
        return raw or "（无结果）"

    @staticmethod
    def _reasoning_text(rec: TraceRecord) -> str:
        """思考内容全文：优先 ``meta["reasoning"]``（collector 投影），
        轻量消息（已剥离）走 ``reasoning_loader`` 懒读（存储 load_msg_extras）。
        取不到返回空串。"""
        text = str(rec.meta.get("reasoning") or "")
        if not text.strip() and rec.reasoning_loader is not None:
            try:
                text = str(rec.reasoning_loader() or "")
            except Exception:
                text = ""
        return text

    def _content_size_text(self, rec: TraceRecord) -> str:
        """内容体量文案：正文 + 思考内容合计字符数（与标题栏口径一致）。"""
        total = len(rec.raw or "") + len(self._reasoning_text(rec))
        return f"{total:,} 字符" if total > 0 else "—"

    def _llm_stat_rows(self, rec: TraceRecord) -> List[Tuple[str, str]]:
        """ASSISTANT 统计页：开始时间 / 总时长 / 首 token 延迟 / 生成 / 吞吐量。

        口径：总时长 = elapsed_ms（请求发出 → 响应完成）；
        首 token 延迟 = ttft_ms（chat_worker 流式首个内容 chunk 打点，落盘字段）；
        生成 = 总时长 − 首 token；吞吐量 = 输出 token ÷ 生成秒。
        估算 token（无 tokens_exact）时吞吐量加 ≈ 前缀。
        """
        model = str(rec.meta.get("model") or "")
        rows: List[Tuple[str, str]] = []
        if model:
            rows.append(("模型", model))
        rows.append(("开始时间", self._full_ts(rec.start_ts)))
        total_ms = rec.duration_ms if rec.duration_ms > 0 else int(rec.meta.get("elapsed_ms") or 0)
        rows.append(("总时长", format_duration(total_ms) if total_ms > 0 else "—"))
        ttft = rec.meta.get("ttft_ms")
        if isinstance(ttft, (int, float)) and ttft > 0:
            rows.append(("首字延迟", format_duration(int(ttft))))
            gen_ms = total_ms - int(ttft)
            rows.append(("生成", format_duration(gen_ms) if gen_ms > 0 else "—"))
            if gen_ms > 0 and rec.tokens > 0:
                tps = rec.tokens / (gen_ms / 1000.0)
                prefix = "" if rec.meta.get("tokens_exact") else "≈"
                rows.append(("吞吐量", f"{prefix}{tps:.1f} tok/s"))
        return rows

    @staticmethod
    def _full_ts(epoch: float) -> str:
        """完整时间戳（毫秒精度）：``2026-09-08 14:53:48.706``。"""
        if not epoch or epoch <= 0:
            return "-"
        import datetime as _dt

        dt = _dt.datetime.fromtimestamp(epoch)
        return dt.strftime("%Y-%m-%d %H:%M:%S.") + f"{dt.microsecond // 1000:03d}"

    def _timing_rows(self, rec: TraceRecord) -> List[Tuple[str, str]]:
        # ASSISTANT：LLM 调用统计（开始时间/总时长/首 token/生成/吞吐量）
        if rec.kind == EntryKind.ASSISTANT:
            return self._llm_stat_rows(rec)
        rows = [("开始时间", self._full_ts(rec.start_ts)), ("状态", rec.status)]
        if rec.duration_ms > 0:
            rows.append(("执行耗时", format_duration(rec.duration_ms)))
        if rec.end_ts > 0:
            rows.append(("结束时间", self._full_ts(rec.end_ts)))
        # 分阶段耗时（仅 TOOL）：perm 里包含权限弹窗等待用户点确认的时间，
        # 这段原本完全不可见（worker 侧是 sleep(0.1) 轮询）。
        phases = rec.meta.get("phases")
        if isinstance(phases, dict) and phases:
            for key, title in (
                ("perm", "权限等待"),
                ("exec", "执行"),
                ("other", "其它"),
            ):
                val = phases.get(key)
                if isinstance(val, (int, float)):
                    rows.append((title, format_duration(int(val))))
        ptc = rec.meta.get("ptc_trace")
        if isinstance(ptc, dict):
            rows.append(("脚本子调用", str(ptc.get("child_calls", 0))))
            elapsed = ptc.get("elapsed_ms")
            if isinstance(elapsed, (int, float)):
                rows.append(("脚本耗时", format_duration(int(elapsed))))
            parallel = ptc.get("max_parallel")
            if isinstance(parallel, int):
                rows.append(("最大并行数", str(parallel)))
            failures = ptc.get("child_failures", 0)
            if failures:
                rows.append(("子调用失败", str(failures)))
            emits = ptc.get("emits", 0)
            if emits:
                rows.append(("emit 次数", str(emits)))
            warning = ptc.get("warning")
            if warning:
                rows.append(("脚本提示", str(warning)))
            if ptc.get("result_budget_exhausted"):
                rows.append(("回传预算", "已耗尽"))
            emit_bytes = ptc.get("last_emit_original_bytes")
            if isinstance(emit_bytes, (int, float)) and emit_bytes > 0:
                suffix = "，摘要已截断" if ptc.get("last_emit_truncated") else ""
                rows.append(("最近 emit 快照", f"{emit_bytes:,.0f} B{suffix}"))
            for key, title in (("call_budget_used", "工具调用预算"), ("queries", "目录查询")):
                value = ptc.get(key)
                if isinstance(value, (int, float)):
                    rows.append((title, f"{value:,.0f}"))
            for key, title in (
                ("bridge_request_bytes", "桥接请求"),
                ("bridge_response_bytes", "桥接回传"),
                ("final_output_bytes", "最终输出"),
                ("rejected_result_bytes", "拒绝回传"),
                ("estimated_bytes_reduced", "压缩估算"),
            ):
                value = ptc.get(key)
                if isinstance(value, (int, float)):
                    rows.append((title, f"{value:,.0f} B"))
            tools = ptc.get("child_tools")
            if isinstance(tools, dict):
                for name, item in sorted(tools.items()):
                    if not isinstance(item, dict):
                        continue
                    calls = item.get("calls", 0)
                    failures = item.get("failures", 0)
                    duration = item.get("elapsed_ms", 0)
                    rows.append((f"子调用 {name}", f"{calls} 次，{duration:g} ms，失败 {failures}"))
        if rec.meta.get("tool_call_id"):
            rows.append(("调用 ID", str(rec.meta["tool_call_id"])))
        return rows

    def _timing(self, rec: TraceRecord) -> Tuple[float, float, float]:
        t0, t1 = self._bounds
        total_ms = max(1.0, (t1 - t0) * 1000)
        offset = max(0.0, (rec.start_ts - t0) * 1000) if rec.start_ts > 0 else 0.0
        # 条带按 span（占用）画，与列表 Waterfall 保持一致
        dur = max(0.0, float(rec.span_ms))
        return offset, dur, total_ms


class _CloseButton(QFrame):
    """标题栏 × 按钮（自绘，跟随主题）。"""

    clicked = pyqtSignal()

    def __init__(self, parent: QWidget = None) -> None:
        super().__init__(parent)
        self.setFixedSize(24, 24)
        self.setCursor(Qt.PointingHandCursor)
        self._pal = ThemePalette()
        self._hover = False

    def set_palette(self, pal: ThemePalette) -> None:
        self._pal = pal
        self.update()

    def enterEvent(self, _e) -> None:  # noqa: N802
        self._hover = True
        self.update()

    def leaveEvent(self, _e) -> None:  # noqa: N802
        self._hover = False
        self.update()

    def mouseReleaseEvent(self, _e) -> None:  # noqa: N802
        self.clicked.emit()

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.Antialiasing, True)
            if self._hover:
                p.setPen(Qt.NoPen)
                p.setBrush(self._pal.line_at(26))
                p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 5, 5)
            p.setPen(QPen(QColor(self._pal.text_muted), 1.8))
            r = self.rect().adjusted(8, 8, -8, -8)
            p.drawLine(r.topLeft(), r.bottomRight())
            p.drawLine(r.topRight(), r.bottomLeft())
        finally:
            p.end()


def _hms(epoch: float) -> str:
    import datetime as _dt

    return _dt.datetime.fromtimestamp(epoch).strftime("%H:%M:%S")


class _ClickLabel(QLabel):
    """可点击的小标签（Turn 徽章）—— hover 加亮、单击发信号。"""

    clicked = pyqtSignal()

    def __init__(self, parent: QWidget = None) -> None:
        super().__init__(parent)
        self._pal = ThemePalette()
        self.setCursor(Qt.PointingHandCursor)

    def set_palette(self, pal: ThemePalette) -> None:
        self._pal = pal
        self._apply_style()

    def set_turn(self, turn_no: int) -> None:
        if turn_no > 0:
            self.setText(f"Turn {turn_no}")
            self.show()
        else:
            self.hide()
        self._apply_style()

    def _apply_style(self) -> None:
        pal = self._pal
        self.setStyleSheet(
            f"color: {pal.q('accent')}; background: {pal.q('accent', 36)};"
            f" border-radius: 3px; padding: 0 6px;"
            f" font-family: '{pal.font_family}'; font-size: {max(9, pal.font_px - 3)}px;"
        )

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)
