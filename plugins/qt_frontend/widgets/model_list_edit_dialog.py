# -*- coding: utf-8 -*-
"""
模型列表编辑器（OpenCode 风格清单，P1-9）

行内启停开关：每行 = 双行文本（模型名 + 灰字能力摘要）+ 能力徽章 + SwitchButton。
- 「模型列表」管存在性（get_models() 返回全部）；
- 「模型关闭列表」管可见性（get_disabled_models()；关闭的模型不在选择器显示，
  但仍在列表里，随时可开回来）。
- 保留：搜索过滤 / Enter 新增 / Ctrl+V 批量粘贴 / Delete 删除（删除 = 移出主
  列表回到候选区，可找回）。
- 裁剪（OpenCode 无此二者，且与 setItemWidget 技术互斥）：拖拽排序、双击行内编辑。
- 「设默认模型」语义退役：「模型名称」由保存链自动维护（见 provider_save_plan）。
"""

from collections import Counter, deque
from operator import itemgetter
from time import perf_counter

from PyQt5.QtCore import (
    QEvent,
    QItemSelection,
    QItemSelectionModel,
    QPersistentModelIndex,
    QSignalBlocker,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWidgets import (
    QHBoxLayout,
    QFrame,
    QGraphicsOpacityEffect,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)
from ..qt.controls import CheckBox, SwitchButton, TransparentToolButton
from ..utils.app_icon import AppIcon

from ..utils.design_tokens import (
    Colors,
    ControlMetrics,
    font_size_css,
    get_unified_scrollbar_style,
    qcolor_from_token,
    scale_font_size,
    set_style_sheet_if_changed,
)
from ..utils.motion import Animations, retarget
from ..utils.appearance import get_font_family_css
from .capability_badges import ModelCapabilityBadges, cap_badge_colors
from .choice_list import ChoiceSearch
from .rounded_menu import ActionMenu
from .inline_disclosure import DisclosureButton, DisclosureMotion
from .flow_layout import FlowLayout  # noqa: F401  （候选区/外部沿用导入路径）

_DUP_COLOR = "#e05656"  # 重复项前景色

_ROW_H = 62  # 行高：名称行 + 元信息行（上下文 + 能力胶囊 + 铅笔）+ 分隔线（实测自然高）
# 同步创建列表数据及首屏行，剩余控件由 QTimer 分批构建，避免阻塞界面。
_DEFER_ROW_THRESHOLD = 12  # 同步建行上限
_ROW_BUILD_BATCH = 6
_ROW_CACHE_LIMIT = 36  # 常规窗口保留数屏，避免反向滚动立即重建
_ROW_BUILD_SECONDS = 0.005  # 给滚动、输入及下一帧绘制留出时间
# 表格列宽（行控件与表头共用）：价格/开关列固定；徽章列随字号缩放（_badges_col_width）
_COL_PRICE_W = 68  # 单个价格列（右对齐；$10.00 实测需 ~46px，余量给名称列）
_COL_SWITCH_W = 68  # 开关列
_BADGE_EDIT_BTN_W = 26  # （已退役）旧能力列尾部编辑按钮占宽，保留常量防外部引用断链
_PRICE_NA = "-"  # models.dev 无价格占位（对齐 opencode 的空价列）

# 可排序列标识：名称 / 启用态 / 四个价格列（与表头标签一一对应）
_SORT_NAME = "name"
_SORT_ENABLED = "enabled"
_SORT_PRICE_KEYS = ("input", "output", "cache_read", "cache_write")
# 表头列标识 → 标签原文（箭头由 _refresh_header_arrows 在其后追加）
_HEADER_TITLES = {"name": "模型", "enabled": "启用"}
_HEADER_TITLES.update(dict(zip(_SORT_PRICE_KEYS, ("输入", "输出", "缓存读", "缓存写"))))


def _fmt_price(v) -> str:
    """价格显示：$/M tokens 两位小数；models.dev 无数据返回占位符"""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
        return _PRICE_NA
    return f"${v:.2f}"


def _badges_col_width() -> int:
    """（已退役）旧「能力」固定列宽。

    能力胶囊已下移到行内元信息行（跟随模型名，不再独占一列），本函数只保留
    导出兼容，不再参与任何布局计算。
    """
    delta = scale_font_size(11) - 11
    return 11 * (11 + delta) + 100 + _BADGE_EDIT_BTN_W


def _accent_rgba(alpha_pct: int) -> str:
    """accent 色 → rgba() 串（QSS 不支持 #RRGGBBAA，透明度按百分比）"""
    color = QColor(Colors.SYSTEM_ACCENT)
    return f"rgba({color.red()}, {color.green()}, {color.blue()}, {alpha_pct / 100:.2f})"


class _ElidedLabel(QLabel):
    """单行省略标签：长模型名不得溢出名称列盖到能力列上。

    QLabel 默认 minimumSizeHint 取全文宽度，布局只能把它撑出边界（用户实测
    长名与徽章叠字）。这里放宽压缩限制（Ignored + minimumWidth 0），并在
    resize/字体变更时按可用宽度重算 elidedText。
    """

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self._full_text = str(text or "")
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(0)

    def set_full_text(self, text: str):
        """换全文（模型名不变，保留接口供后续复用）"""
        self._full_text = str(text or "")
        self._apply_elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_elide()

    def _apply_elide(self):
        """按当前字体与宽度截断；文本未变时不动（防 setText → 布局 → resize 递归）"""
        metrics = self.fontMetrics()
        elided = metrics.elidedText(self._full_text, Qt.ElideRight, max(self.width(), 0))
        if elided != self.text():
            self.setText(elided)

class _RowSwitch(SwitchButton):
    """模型行仅显示开关，保持列宽固定。"""

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.setFixedWidth(44)


class _ModelRowWidget(QWidget):
    """单个模型行（setItemWidget 真控件）：双行文本 + 能力徽章 + 启停开关。"""

    def __init__(
        self,
        name: str,
        caps: dict,
        enabled: bool,
        on_toggle,  # Callable[[str, bool], None]
        on_edit_caps=None,  # Callable[[str], None] | None
        parent=None,
    ):
        super().__init__(parent)
        self.model_name = str(name)
        self._on_toggle = on_toggle
        self._on_edit_caps = on_edit_caps
        self._duplicate = False
        caps = caps or {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        row = QHBoxLayout()
        row.setContentsMargins(12, 4, 8, 4)
        row.setSpacing(0)

        # 名称列：模型名 + 元信息行（上下文 · 能力胶囊 · 编辑按钮）
        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)
        self.name_label = _ElidedLabel(self.model_name, self)
        text_col.addWidget(self.name_label)

        # 元信息行（第二行）：上下文灰字 + 能力胶囊 + 铅笔，全部左对齐串成一行。
        # 胶囊从原「能力列」下移到此（用户要求）：省掉一个 313px 固定列，
        # 名称列拿回全部宽度；胶囊天然紧跟模型名，扫读时不用横跳。
        self._meta_row = QHBoxLayout()
        self._meta_row.setContentsMargins(0, 0, 0, 0)
        self._meta_row.setSpacing(6)
        self.sub_label = QLabel(self._summary_text(caps), self)
        self._meta_row.addWidget(self.sub_label, 0, Qt.AlignVCenter)
        # 灰字行恒在布局里，空文本靠隐藏让位：能力声明编辑后可能从「无上下文」
        # 变为「有上下文」，若初始未 addWidget，后续 setVisible(True) 不会显示
        self.sub_label.setVisible(bool(self.sub_label.text()))
        self.badges = self._make_badges(caps)
        # Minimum 横向策略：窄窗时先压上下文文字与尾部 stretch，胶囊不缩
        # （默认 Preferred 会被压扁到 43px，三个 chip 挤成一团）
        self.badges.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Preferred)
        self._meta_row.addWidget(self.badges, 0, Qt.AlignVCenter)
        # 铅笔紧跟胶囊尾巴（用户选定的位置）：视觉上属于这串胶囊，
        # 比固定列更贴「改这几个胶囊」的意图
        self.caps_btn = TransparentToolButton(AppIcon.EDIT, self)
        self.caps_btn.setFixedSize(20, 20)
        self.caps_btn.setIconSize(QSize(12, 12))
        self.caps_btn.setToolTip("编辑模型能力（多模态 / 思考 / 上下文长度）")
        self.caps_btn.clicked.connect(self._emit_edit_caps)
        # 默认半透明：每行一个铅笔常亮会抢过内容，hover 才提到满不透明
        self._caps_btn_fx = QGraphicsOpacityEffect(self.caps_btn)
        self._caps_btn_fx.setOpacity(0.4)
        self.caps_btn.setGraphicsEffect(self._caps_btn_fx)
        self._edit_motion = None
        self._edit_hover = False
        self._edit_focus = False
        self.caps_btn.installEventFilter(self)
        self._meta_row.addWidget(self.caps_btn, 0, Qt.AlignVCenter)
        self._meta_row.addStretch(1)
        text_col.addLayout(self._meta_row)
        row.addLayout(text_col, 1)

        # 价格四列（caps["cost"] 来自 models.dev，$/M tokens；无数据显示 "-"；
        # 不设独立 tooltip：行 tooltip 已含能力细节，多重悬浮反而乱）
        cost = caps.get("cost") if isinstance(caps.get("cost"), dict) else {}
        self.price_labels: list = []
        for key in ("input", "output", "cache_read", "cache_write"):
            lbl = QLabel(_fmt_price(cost.get(key)), self)
            lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            lbl.setFixedWidth(_COL_PRICE_W)
            self.price_labels.append(lbl)
            row.addWidget(lbl)

        # 开关列：开关旁不显 On/Off 文字（QLabel 恒占宽且与双行文本行打架；
        # 启用态已由行淡化表达）；_RowSwitch 隐藏空 label 消除右侧悬空空白
        self.switch = _RowSwitch(self)
        self.switch.setChecked(enabled)
        self.switch.checkedChanged.connect(self._emit_toggle)
        switch_holder = QWidget(self)
        switch_holder.setFixedWidth(_COL_SWITCH_W)
        switch_lay = QHBoxLayout(switch_holder)
        switch_lay.setContentsMargins(0, 0, 0, 0)
        switch_lay.addWidget(self.switch, 0, Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(switch_holder, 0, Qt.AlignVCenter)

        outer.addLayout(row)

        # 行底分隔线（表格行界线，opencode 风格）
        self._line = QFrame(self)
        self._line.setFixedHeight(1)
        outer.addWidget(self._line)

        self._apply_text_style()

    def _make_badges(self, caps: dict) -> ModelCapabilityBadges:
        """构造芯片行（chip 自带 tooltip 清空：行级 tooltip 统一说明来源）"""
        badges = ModelCapabilityBadges(caps or {}, parent=self)
        for attr in ("think_label", "effort_label", "vision_label"):
            chip = getattr(badges, attr, None)
            if chip is not None:
                chip.setToolTip("")
        return badges

    def _emit_edit_caps(self):
        if callable(self._on_edit_caps):
            self._on_edit_caps(self.model_name)

    def update_caps(self, caps: dict):
        """重设能力数据（声明变更后局部刷新：灰字 / 价格 / 徽章全量重画）"""
        caps = caps or {}
        self.sub_label.setText(self._summary_text(caps))
        self.sub_label.setVisible(bool(self.sub_label.text()))
        cost = caps.get("cost") if isinstance(caps.get("cost"), dict) else {}
        for lbl, key in zip(self.price_labels, ("input", "output", "cache_read", "cache_write")):
            lbl.setText(_fmt_price(cost.get(key)))
        old = self.badges
        if old._caps == caps:
            return
        # 原位替换：铅笔紧跟胶囊，新徽章必须插回同一位置（sub_label 之后）
        pos = self._meta_row.indexOf(old) if old is not None else 1
        if pos < 0:
            pos = 1
        if old is not None:
            self._meta_row.removeWidget(old)
            old.setParent(None)
            old.deleteLater()
        self.badges = self._make_badges(caps)
        self.badges.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Preferred)
        self._meta_row.insertWidget(pos, self.badges, 0, Qt.AlignVCenter)
        self._apply_text_style()

    @staticmethod
    def _summary_text(caps: dict) -> str:
        """灰字摘要：只留上下文长度。能力细节由同一行的胶囊表达，
        长文本不重复（用户反馈列表「混乱」）"""
        caps = caps or {}
        ctx = caps.get("context_limit")
        if isinstance(ctx, int) and ctx > 0:
            return f"上下文 {ctx // 1000}K" if ctx >= 1000 else f"上下文 {ctx}"
        return ""

    def _emit_toggle(self, checked):
        if callable(self._on_toggle):
            self._on_toggle(self.model_name, bool(checked))

    def set_enabled_state(self, enabled: bool, animate: bool = False):
        """外部同步开关态（不触发回调；供 set_disabled_models 批量刷新）"""
        if self.switch.isChecked() == enabled:
            return
        self.switch.blockSignals(True)
        self.switch.setChecked(enabled)
        self.switch.blockSignals(False)
        self._apply_state_colors()

    def set_duplicate(self, duplicate: bool):
        """重复项标红（不阻止操作；保存链仍会去重）"""
        if self._duplicate == duplicate:
            return
        self._duplicate = bool(duplicate)
        self._apply_state_colors()

    def _apply_text_style(self):
        Colors.refresh()
        set_style_sheet_if_changed(
            self.name_label,
            f"font-weight: 600; {get_font_family_css()} {font_size_css(14)}; background: transparent; border: none;"
        )
        set_style_sheet_if_changed(
            self.sub_label,
            f"color: {Colors.TEXT_MUTED}; {get_font_family_css()} {font_size_css(11)}; "
            f"background: transparent; border: none;"
        )
        # 价格列：启用态正文色、关闭/重复态灰化（opencode 关闭模型整行变灰的等价表达）
        price_style = f"{get_font_family_css()} {font_size_css(12)}; background: transparent; border: none;"
        for lbl in self.price_labels:
            set_style_sheet_if_changed(lbl, price_style)
        set_style_sheet_if_changed(self._line, f"background-color: {Colors.BORDER}; border: none;")
        # 字体/字号变化会改 fontMetrics → 省略结果需重算
        self.name_label._apply_elide()
        self._apply_state_colors()

    def showEvent(self, event):
        super().showEvent(event)
        # 首次挂入 QListWidget 时，Qt 会在 polish 中重置子控件的调色板。
        self._apply_state_colors()

    def _apply_state_colors(self):
        # 启停只改变前景色，避免每行重新解析七份 QSS 并重算字体和省略宽度。
        override = _DUP_COLOR if self._duplicate else (None if self.switch.isChecked() else Colors.TEXT_MUTED)
        for label in (self.name_label, *self.price_labels):
            base = Colors.TEXT_PRIMARY if label is self.name_label else Colors.TEXT_SECONDARY
            palette = label.palette()
            palette.setColor(label.foregroundRole(), qcolor_from_token(override or base))
            label.setPalette(palette)

    def eventFilter(self, obj, event):
        if obj is self.caps_btn:
            kind = event.type()
            if kind in (QEvent.Enter, QEvent.Leave):
                self._edit_hover = kind == QEvent.Enter
            elif kind in (QEvent.FocusIn, QEvent.FocusOut):
                self._edit_focus = kind == QEvent.FocusIn
            elif kind == QEvent.Hide:
                self._edit_hover = self._edit_focus = False
            else:
                return False
            self._update_edit_hint()
        return False

    def _update_edit_hint(self):
        target = 1.0 if self._edit_hover or self._edit_focus else 0.4
        effect = self._caps_btn_fx
        if self.caps_btn.isVisible() and Animations.motion_enabled():
            if self._edit_motion is None:
                self._edit_motion = QPropertyAnimation(effect, b"opacity", self)
            if retarget(
                self._edit_motion,
                effect.opacity(),
                target,
                duration=Animations.HOVER_MS,
                curve=Animations.EASE_HOVER,
                epsilon=1 / 255,
            ):
                return
        elif self._edit_motion is not None:
            self._edit_motion.stop()
        effect.setOpacity(target)

    def refresh_style(self):
        self._apply_text_style()
        self.badges.refresh_style()


class _ModelRowDelegate(QStyledItemDelegate):
    """快速滚动时先绘制模型名，下一拍补齐价格、能力与开关。"""

    needsRows = pyqtSignal()

    _retiring = None

    def sizeHint(self, option, index):
        return QSize(0, _ROW_H)

    def recycle(self, item, row):
        # setItemWidget 注册的是持久编辑器。通过委托收回它，避免迁移子控件、
        # 重刷整行样式，也不干涉 Qt 对普通删除和模型重置的处理。
        self._retiring = row
        try:
            self.parent().closePersistentEditor(item)
            return self._retiring is None
        finally:
            self._retiring = None

    def destroyEditor(self, editor, index):
        if editor is self._retiring:
            editor.hide()
            self._retiring = None
        else:
            super().destroyEditor(editor, index)

    def paint(self, painter, option, index):
        view = self.parent()
        super().paint(painter, option, index)
        # 选中标记由委托绘制。控件尚未挂载或已回收时，选中态仍然可见。
        if option.state & QStyle.State_Selected:
            painter.save()
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.NoPen)
            painter.setBrush(qcolor_from_token(Colors.TEXT_ACCENT))
            painter.drawRoundedRect(QRectF(option.rect.x() + 3, option.rect.center().y() - 9, 3, 18), 1.5, 1.5)
            painter.restore()
        if view.itemWidget(view.item(index.row())) is not None:
            return
        # 首帧就按控件的双行布局对齐，挂载开关和元信息时名称不再从行中央跳到上方。
        painter.save()
        font = view.font()
        font.setPixelSize(scale_font_size(14))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(qcolor_from_token(Colors.TEXT_PRIMARY))
        prices_and_switch = 4 * _COL_PRICE_W + _COL_SWITCH_W
        bounds = option.rect.adjusted(12, 4, -8 - prices_and_switch, 0)
        bounds.setHeight((_ROW_H - 10) // 2)
        text = painter.fontMetrics().elidedText(str(index.data(Qt.UserRole) or ""), Qt.ElideRight, max(0, bounds.width()))
        painter.drawText(bounds, Qt.AlignLeft | Qt.AlignVCenter | Qt.TextSingleLine, text)
        painter.restore()
        self.needsRows.emit()


class _CandidateList(QListWidget):
    """候选随外层设置页滚动。行高由样式决定，开合中只限制列表的可见高度。"""

    def __init__(self):
        super().__init__()
        self.setObjectName("candidateModels")
        self.setAccessibleName("候选模型，按回车加回")
        self.setUniformItemSizes(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMinimumHeight(0)
        self.setCursor(Qt.PointingHandCursor)
        self.hide()

    def sizeHint(self):
        height = self.sizeHintForRow(0) * self.count() + 10 if self.count() else 0
        return QSize(0, height)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if not event.isAutoRepeat() and self.currentItem() is not None:
                self.itemClicked.emit(self.currentItem())
            event.accept()
            return
        super().keyPressEvent(event)


class _SortHeader(QPushButton):
    """列名和方向即时更新，底部短线只在切列时过渡。"""

    def __init__(self, column, parent):
        super().__init__(_HEADER_TITLES[column], parent)
        self.setAutoDefault(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._column = column
        self._level = 0.0
        self._motion = QVariantAnimation(self)
        self._motion.valueChanged.connect(self._set_level)
        self._active = False
        self._progress = None

    def set_progress(self, progress):
        if self._progress == progress:
            return
        self._progress = progress
        self.setAccessibleDescription("" if progress is None else f"正在读取价格，已完成 {progress:.0%}")
        self.update(0, self.height() - 3, self.width(), 3)

    def set_sort(self, active, descending):
        self.setFixedHeight(max(26, scale_font_size(11) + 12))
        title = _HEADER_TITLES[self._column]
        self.setText(title + ((" ↓" if descending else " ↑") if active else ""))
        self.setAccessibleName(title + (("，降序" if descending else "，升序") if active else "，可排序"))
        self.setToolTip("按" + title + ("降序排列" if active and not descending else "升序排列"))
        if self._active == active:
            return
        self._active = active
        target = float(active)
        if not retarget(
            self._motion,
            self._level,
            target,
            duration=Animations.HOVER_MS if self.isVisible() else 0,
            curve=Animations.EASE_HOVER,
            epsilon=1 / 255,
        ):
            self._set_level(target)

    def _set_level(self, value):
        self._level = value
        self.update(0, self.height() - 3, self.width(), 3)

    def hideEvent(self, a0):
        self._motion.stop()
        self._level = float(self._active)
        super().hideEvent(a0)

    def keyPressEvent(self, a0):
        event = a0
        if event is not None and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not event.isAutoRepeat():
                self.click()
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, a0):
        super().paintEvent(a0)
        if not self._level and self._progress is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(qcolor_from_token(Colors.TEXT_ACCENT))
        if self._column == _SORT_NAME:
            center = 20
        elif self._column == _SORT_ENABLED:
            center = self.width() / 2
        else:
            center = self.width() - 22
        if self._progress is not None:
            track = QRectF(center - 14, self.height() - 2, 28, 2)
            painter.setBrush(qcolor_from_token(Colors.BORDER))
            painter.drawRoundedRect(track, 1, 1)
            painter.setBrush(qcolor_from_token(Colors.TEXT_ACCENT))
            track.setWidth(max(2, 28 * self._progress))
            painter.drawRoundedRect(track, 1, 1)
        else:
            half = 14 * self._level
            painter.drawRoundedRect(QRectF(center - half, self.height() - 2, 2 * half, 2), 1, 1)


def _split_model_input(text: str) -> list:
    """把用户输入拆成模型名列表：换行/逗号（含中文逗号）分隔，去空去重保序"""
    raw = text.replace("\r\n", "\n").replace("\r", "\n").replace("，", ",")
    tokens = [t.strip() for chunk in raw.split("\n") for t in chunk.split(",")]
    seen, out = set(), []
    for t in tokens:
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out


class ModelListEditorWidget(QWidget):
    """模型列表编辑器（OpenCode 风格清单）— 可内嵌到表单卡片中。

    交互：Enter 新增 / Delete 删除（回候选区可找回）/ Ctrl+V 批量粘贴 /
    搜索过滤 / 行内开关启停。无拖拽、无双击编辑（setItemWidget 互斥 + OpenCode
    形态裁剪）；「设默认」语义退役，「模型名称」由保存链自动维护。
    """

    def __init__(
        self,
        models: list | None = None,
        parent=None,
        default_model: str = "",
        provider_name: str = "",
    ):
        super().__init__(parent)
        # default_model 参数保留接收但已废弃（星标语义退役，P1-9）：调用方
        # （provider_edit_card）构造点未同步清理，收下不用的参数避免破签名。
        # 候选区状态（折叠/展开 + 数据源）
        self._disabled: set = set()
        self._caps_cache: dict = {}
        self._sources_cache: dict = {}
        self._provider_name = str(provider_name or "").strip()
        self._provider_changed = False
        self._candidate_models: list = []
        self._candidate_expanded = False
        self._candidate_folded_hint = "其他"
        # 排序态：列标识 + 是否降序（空 = 未排序，保持磁盘/新增顺序）
        self._price_timer = QTimer(self)
        self._price_timer.timeout.connect(self._sort_rows)
        self._price_rows: list[tuple[QListWidgetItem, float]] = []
        self._sort_col: str = ""
        self._sort_desc = False
        # 只看启用（与搜索关键词叠加过滤）
        self._only_enabled = False
        # 分批建行队列：待建行控件的 item（数据已同步建好，见 _make_row_item）
        self._pending_rows: list = []
        self._pending_order_dirty = False
        self._filter_rows = None
        self._mounted_rows: deque[QPersistentModelIndex] = deque()
        self._duplicate_names: set[str] = set()
        self._row_build_timer: QTimer | None = None
        self._init_ui(self._dedupe(models or []))
        self.refresh_style()

    @staticmethod
    def _dedupe(models) -> list:
        """去重保序（P0：磁盘「模型列表」可能积累重复，任何写主列表的入口
        都过这里——重复行会触发重复名场景的一切边界问题）"""
        seen: set = set()
        out: list = []
        for m in models or []:
            name = str(m or "").strip()
            if name and name not in seen:
                seen.add(name)
                out.append(name)
        return out

    def _build_header(self) -> QWidget:
        """表头行：与行控件共用列宽常量（改列宽两处同步）；样式走 objectName QSS"""
        header = QWidget(self)
        # ★ objectName 是 _build_qss 里 `QWidget#modelTableHeader` 的唯一锚点。
        # 此前从未设置 → 整条表头规则（含文字色/底边线）静默失效，表头在深色
        # 主题下仍走系统默认黑字（用户实测）。
        header.setObjectName("modelTableHeader")
        lay = QHBoxLayout(header)
        # 左右比行控件多 1px：QListWidget QSS 边框把 viewport 内容整体推移 1px，
        # 表头直接在 layout 里不吃这 1px，补偿后列线才对齐
        lay.setContentsMargins(9, 0, 9, 0)
        lay.setSpacing(0)
        # 可点列的标签原文（排序箭头在其后追加；改文案两处同步）
        self._header_cols: dict = {}

        for col in (_SORT_NAME, *_SORT_PRICE_KEYS, _SORT_ENABLED):
            button = _SortHeader(col, header)
            button.clicked.connect(lambda _, c=col: self._on_header_clicked(c))
            self._header_cols[col] = button
            if col != _SORT_NAME:
                button.setFixedWidth(_COL_SWITCH_W if col == _SORT_ENABLED else _COL_PRICE_W)
            lay.addWidget(button, int(col == _SORT_NAME))
        return header

    # ── 表头排序（视图即落盘：sortItems 直接改变 get_models() 的顺序）────

    def _on_header_clicked(self, col: str):
        """点列头：同列切换升降，换列重置为升序（价格升序 = 便宜优先）"""
        self._cancel_price_sort()
        if col == self._sort_col:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_col = col
            self._sort_desc = False
        self._apply_sort()

    def _price_of(self, name: str, key: str):
        """取单列价格；无数据/非法值返回 None（排序时统一垫底）"""
        cost = (self._caps_for(name) or {}).get("cost")
        value = cost.get(key) if isinstance(cost, dict) else None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            return None
        return float(value)

    def _cancel_price_sort(self):
        if self._price_timer.isActive():
            self._price_timer.stop()
            self._header_cols[self._sort_col].set_progress(None)
        self._price_rows = []

    def _apply_sort(self):
        self._cancel_price_sort()
        if self._sort_col in _SORT_PRICE_KEYS and self.isVisible() and self.listWidget.count() > 128:
            self._refresh_header_arrows()
            self._header_cols[self._sort_col].set_progress(0.0)
            self._price_timer.start(0)
        else:
            self._sort_rows()

    def _sort_rows(self, *, finish=False):
        """原地更新列表顺序，保留行控件、隐藏态与持久索引。"""
        col = self._sort_col
        if not col:
            return
        view = self.listWidget
        desc = self._sort_desc
        pending = self._price_timer.isActive()
        if col in _SORT_PRICE_KEYS:
            # 查价可能依赖界面线程。每拍只记录后续行的键，整批就绪前不移动任何行。
            deadline = perf_counter() + _ROW_BUILD_SECONDS if pending and not finish else None
            rows = self._price_rows
            count = view.count()
            missing = float("-inf") if desc else float("inf")
            for i in range(len(rows), count):
                item = view.item(i)
                assert item is not None
                price = self._price_of(item.data(Qt.ItemDataRole.UserRole), col)
                rows.append((item, missing if price is None else price))
                if deadline and len(rows) % 8 == 0 and len(rows) < count and perf_counter() >= deadline:
                    self._header_cols[col].set_progress(len(rows) / count)
                    return
            self._cancel_price_sort()
        else:
            rows = []
            for i in range(view.count()):
                item = view.item(i)
                assert item is not None
                name = item.data(Qt.ItemDataRole.UserRole)
                rows.append((item, name.lower() if col == _SORT_NAME else name in self._disabled))

        ordered = sorted(rows, key=itemgetter(1), reverse=desc)
        if any(a is not b for a, b in zip(rows, ordered)):
            # Qt 原生列表只按 DisplayRole 排序。只屏蔽写临时键的通知，排序期间必须
            # 让视图正常接收 layoutChanged。返回前清空键，行内组件始终独占文字。
            try:
                with QSignalBlocker(view.model()):
                    for rank, (item, _) in enumerate(ordered):
                        item.setData(Qt.ItemDataRole.DisplayRole, rank)
                view.sortItems(Qt.SortOrder.AscendingOrder)
            finally:
                with QSignalBlocker(view.model()):
                    for item, _ in ordered:
                        item.setData(Qt.ItemDataRole.DisplayRole, None)
        self._prioritize_pending_rows()
        if not pending:
            self._refresh_header_arrows()

    def _refresh_header_arrows(self):
        """排序列和普通列都显式设置颜色，避免换主题时沿用系统调色板。"""
        for col, button in (getattr(self, "_header_cols", None) or {}).items():
            active = col == self._sort_col
            button.set_sort(active, self._sort_desc)
            color = Colors.TEXT_ACCENT if active else Colors.TEXT_MUTED
            align = "left" if col == _SORT_NAME else "center" if col == _SORT_ENABLED else "right"
            set_style_sheet_if_changed(button, f"QPushButton {{ color: {color}; text-align: {align}; }}")

    def _build_qss(self) -> str:
        """构建主题 QSS（refresh_style 时重建，保证颜色/字号随系统）"""
        Colors.refresh()
        # 选中/hover 用 accent 低透明度浅色（用户反馈：原实底色太深）。
        # 三档递进：hover 6% < 选中 10% < 选中+hover 14%，文字一律 TEXT_PRIMARY。
        return f"""
            QWidget {{
                background: transparent;
            }}
            QCheckBox {{
                color: {Colors.TEXT_PRIMARY};
                spacing: 5px;
            }}
            QCheckBox::indicator {{
                width: 12px;
                height: 12px;
                border-radius: 3px;
                border: 1px solid {Colors.TEXT_MUTED};
            }}
            QCheckBox::indicator:checked {{
                border-color: {Colors.INPUT_FOCUS_BORDER};
                background-color: {Colors.INPUT_FOCUS_BORDER};
            }}
            QListWidget {{
                background-color: {Colors.CONTENT_BG};
                color: {Colors.TEXT_PRIMARY};
                border: 1px solid {Colors.BORDER};
                border-radius: {ControlMetrics.RADIUS}px;
                {get_font_family_css()}
                font-size: {scale_font_size(13)}px;
                outline: none;
            }}
            QListWidget::item {{
                background-color: transparent;
                padding: 0px;
                border-radius: 3px;
            }}
            QListWidget::item:hover {{
                background-color: {_accent_rgba(6)};
            }}
            QListWidget::item:selected {{
                background-color: {_accent_rgba(10)};
                color: {Colors.TEXT_PRIMARY};
            }}
            QListWidget::item:selected:hover {{
                background-color: {_accent_rgba(14)};
            }}
            QLineEdit {{
                background: transparent;
                color: {Colors.TEXT_PRIMARY};
                border: none;
                padding: 0 4px;
                {get_font_family_css()}
                font-size: {scale_font_size(12)}px;
            }}
            QLabel#editorHint {{
                color: {Colors.TEXT_MUTED};
                {font_size_css(10)} {get_font_family_css()}
                background: transparent; border: none; padding: 0;
            }}
            QPushButton#candidateLink, QPushButton#candidateRestore, QPushButton#modelAdd {{
                color: {Colors.TEXT_SECONDARY}; {font_size_css(12)} {get_font_family_css()}
                background: transparent; border: 1px solid transparent;
                border-radius: {ControlMetrics.RADIUS}px; padding: 4px 6px;
            }}
            QPushButton#candidateRestore, QPushButton#modelAdd {{
                color: {Colors.TEXT_ACCENT}; background: {Colors.SELECTED_BG}; padding: 4px 12px;
            }}
            QPushButton#candidateLink:hover, QPushButton#candidateRestore:hover, QPushButton#modelAdd:hover {{
                color: {Colors.TEXT_ACCENT}; background: {Colors.HOVER_BG};
            }}
            QPushButton#candidateRestore:focus, QPushButton#modelAdd:focus, QListWidget#candidateModels:focus {{
                border-color: {Colors.INPUT_FOCUS_BORDER};
            }}
            QListWidget#candidateModels::item {{ height: 30px; padding: 0 12px; }}
            QWidget#modelTableHeader {{
                background: transparent;
                border: none;
                border-bottom: 1px solid {Colors.BORDER};
            }}
            QWidget#modelTableHeader QPushButton {{
                {font_size_css(11)} {get_font_family_css()}
                background: transparent; border: 1px solid transparent; font-weight: 600;
                border-radius: 5px; padding: 0 3px;
            }}
            QWidget#modelTableHeader QPushButton:hover {{ background: {Colors.HOVER_BG}; }}
            QWidget#modelTableHeader QPushButton:pressed {{ background: {Colors.SELECTED_BG}; }}
            QWidget#modelTableHeader QPushButton:focus {{ border-color: {Colors.INPUT_FOCUS_BORDER}; }}
        """ + get_unified_scrollbar_style(6)

    def refresh_style(self):
        """主题/字号变更时刷新样式（由宿主卡片 refresh_style 链调用）。

        ⚠ 防御式取属性：本方法可能在构造链早期被调用（宿主 refresh 链 / 主题广播），
        此时部分子控件尚未创建 → 直接 `self.xxx` 会 AttributeError 崩在构造路径上
        （用户实测：卡片墙选预置服务商进表单即崩）。用 getattr 逐个守卫，缺谁跳谁。
        """
        sheet = self._build_qss()
        # 重开卡片时宿主会再发外观刷新。相同样式不让 Qt 重新 polish 数千个子控件。
        # 行内价格调色板和能力徽章有独立配色，不能只比较容器样式。
        signature = (sheet, Colors.TEXT_SECONDARY, Colors.SYSTEM_ACCENT, cap_badge_colors())
        if self.__dict__.get("_list_style") == signature and self.styleSheet() == sheet:
            return
        set_style_sheet_if_changed(self, sheet)
        search = getattr(self, "searchEdit", None)
        if search is not None:
            search.setPlaceholderText("搜索模型，按回车添加，批量粘贴可用逗号或换行分隔")
        title = getattr(self, "candidate_title", None)
        if title is not None:
            set_style_sheet_if_changed(title, "")  # 样式走 QSS objectName 选择器
        lw = getattr(self, "listWidget", None)
        if lw is not None:
            for row in self._mounted_widgets():
                try:
                    row.refresh_style()
                except RuntimeError:
                    pass
        # 主题切换后 accent 色变 → 排序列箭头色需重建
        self._refresh_header_arrows()
        if lw is not None and search is not None and title is not None:
            self._list_style = signature

    def set_provider_name(self, name: str):
        """切换所属服务商（新建卡切下拉时调用）：能力查询跟随，缓存作废。

        已建行不重建（调用方随后的 set_models 会以新 provider 重建主列表）。
        """
        self._cancel_price_sort()
        self._provider_name = str(name or "").strip()
        self._provider_changed = True
        self._caps_cache.clear()
        self._sources_cache.clear()

    def _caps_for(self, name: str) -> dict:
        """查模型能力：声明层 + 自动链合成（refresh 时批量查一次缓存复用）。

        带 provider 名走 get_model_capabilities 的 L-1 插件 per-model 层——
        服务商私有模型 ID（如 CodeBuddy 的 claude-opus-4.8 带点命名）在
        models.dev 不存在，不带 provider 查会全链落空、能力列全 "-"。
        用户在能力弹窗里的声明（ModelOverrides 六键）作为 L0 优先于自动链。
        """
        if name not in self._caps_cache:
            caps, sources = self._compute_caps(name)
            self._caps_cache[name] = caps
            self._sources_cache[name] = sources
        return self._caps_cache[name]

    def _compute_caps(self, name: str) -> tuple:
        """按 resolve 链解析单模型能力，返回 (caps, sources)"""
        try:
            from ..dependencies import model_metadata

            sources: dict = {}
            caps = model_metadata.resolve_capabilities_for_model(name, self._provider_name, sources) or {}
            return caps, sources
        except Exception:
            return {}, {}

    def _tooltip_for(self, name: str) -> str:
        """行 tooltip：能力短语 + 上下文生效层（防把兜底值当真实数据）"""
        try:
            from ..dependencies import model_declarations
            from .capability_badges import build_capability_tooltip

            parts = []
            text = build_capability_tooltip(self._caps_for(name))
            if text:
                parts.append(text)
            label = model_declarations.describe_source((self._sources_cache.get(name) or {}).get("context_limit"))
            if label:
                parts.append(f"上下文来源: {label}")
            return "\n".join(parts)
        except Exception:
            return ""

    def _on_row_edit_caps(self, name: str):
        """打开能力声明弹窗；保存后写 ModelOverrides 并只刷新对应行"""
        try:
            from ..dependencies import model_declarations
            from ..dependencies import base_settings
            from .model_capability_edit_dialog import ModelCapabilityEditDialog

            dialog = ModelCapabilityEditDialog(name, self._provider_name, parent=self.window())
            dialog.exec_()
            if not dialog.saved:
                return
            # ⚠ set 是实例方法：Settings.set(item, value) 会把 item 当 self 直接抛
            # AttributeError（被兜底 except 吞成「保存没反应」），必须走单例实例
            settings = base_settings()
            overrides = dict(settings.llm_model_overrides.value or {})
            updated = model_declarations.apply_declarations(overrides, self._provider_name, name, dialog.declared)
            # 接口入口（模型级协议路由）与六键同条目落盘；空值 = 删键 = 自动
            updated = model_declarations.apply_protocol_entry(updated, self._provider_name, name, dialog.protocol_entry)
            settings.set(settings.llm_model_overrides, updated, save=True)
            self._caps_cache.pop(name, None)
            self._sources_cache.pop(name, None)
            self._price_rows.clear()
            row = self._row_of(name)
            if row is not None and hasattr(row, "update_caps"):
                row.update_caps(self._caps_for(name))
                row.setToolTip(self._tooltip_for(name))
        except Exception as e:
            from loguru import logger

            logger.opt(exception=True).warning(f"[ModelList] 能力声明编辑失败: {e}")

    def _make_row_item(self, name: str, insert_at: int = -1, defer: bool = False) -> QListWidgetItem:
        """创建一行：模型名存 Qt.UserRole（item 本体**零绘制文本**，防与行容器
        双绘叠印——P0 用户实测）；行控件负责全部显示；insert_at>=0 时头插。

        defer=True：item 同步入列表（数据立即可查），行控件入分批队列异步建
        （大批量时避免同步构建冻结 UI）；defer=False 保持旧行为同步建。
        """
        item = QListWidgetItem()
        item.setData(Qt.UserRole, str(name))
        if insert_at < 0:
            self.listWidget.addItem(item)
        else:
            self.listWidget.insertItem(insert_at, item)
        if defer:
            self._pending_rows.append(item)
        else:
            self._build_row_for(item)
        return item

    def _build_row_for(self, item: QListWidgetItem, row=None):
        """为已入列的 item 构建并挂载行控件（行位置由 item 决定，与建行顺序无关）"""
        name = str(item.data(Qt.UserRole) or "")
        caps = self._caps_for(name)
        if row is not None:
            row.model_name = name
            row.name_label.set_full_text(name)
            row.update_caps(caps)
            row.set_enabled_state(name not in self._disabled)
        else:
            row = _ModelRowWidget(
                name,
                caps,
                enabled=name not in self._disabled,
                on_toggle=self._on_row_toggle,
                on_edit_caps=self._on_row_edit_caps,
                parent=self.listWidget.viewport(),
            )
        row.setToolTip(self._tooltip_for(name))
        row.set_duplicate(name in self._duplicate_names)
        # 行容器横向 Expanding：跟随 viewport 拉满（防窄窗口下挤压叠印）
        row.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.listWidget.setItemWidget(item, row)
        self._mounted_rows.append(QPersistentModelIndex(self.listWidget.indexFromItem(item)))
        return row

    def _mounted_widgets(self):
        """更新外观和批量状态时只访问仍有控件的行。未挂载的行在建行时读取最新状态。"""
        for index in self._mounted_rows:
            if index.isValid():
                row = self.listWidget.itemWidget(self.listWidget.item(index.row()))
                if row is not None:
                    yield row

    def _schedule_row_build(self):
        """有待建行或连续少量头插超出缓存时，下一拍按视口处理。"""
        if not self._pending_rows and len(self._mounted_rows) <= _ROW_CACHE_LIMIT:
            return
        if self._row_build_timer is None:
            self._row_build_timer = QTimer(self)
            self._row_build_timer.setInterval(0)
            self._row_build_timer.timeout.connect(self._build_visible_rows)
        if not self._row_build_timer.isActive():
            self._row_build_timer.start()

    def _build_visible_rows(self):
        # 主列表高度是全部结果的高度，真正的裁剪来自外层设置卡片。
        # 每拍重取可见区域，快滚、排序或筛选后不再为上一屏消耗预算。
        view = self.listWidget
        rect = view.viewport().visibleRegion().boundingRect()
        candidates = []
        if not rect.isEmpty():
            # 贴底时末行直接可操作，避免拖到底等前面两批都构建好。
            at_end = rect.bottom() == view.viewport().rect().bottom()
            y = rect.bottom() if at_end else rect.top()
            while rect.top() <= y <= rect.bottom() and len(candidates) < _ROW_BUILD_BATCH:
                item = view.itemAt(rect.center().x(), y)
                if item is None:
                    # 列表下缘有少量留白。
                    if at_end and y == rect.bottom():
                        y -= 8
                        continue
                    break
                if view.itemWidget(item) is None:
                    candidates.append(item)
                bounds = view.visualItemRect(item)
                y = min(y - 1, bounds.top() - 1) if at_end else max(y + 1, bounds.bottom() + 1)
        if candidates:
            self._build_rows_batch(candidates, rect)
        else:
            self._row_build_timer.stop()
            if not rect.isEmpty():
                self._trim_rows(rect)

    def _trim_rows(self, rect, *, reuse=False):
        """按需取回一行或分批释放多余控件，保留选中态、键盘焦点和视口邻行。"""
        limit = max(_ROW_CACHE_LIMIT, rect.height() // _ROW_H + _DEFER_ROW_THRESHOLD)
        mounted = self._mounted_rows
        if reuse:
            limit -= 1
        if len(mounted) <= limit:
            return None
        view = self.listWidget
        keep = rect.adjusted(0, -2 * _ROW_H, 0, 2 * _ROW_H)
        focus = self.focusWidget()
        # 持久索引随排序和头插移动，已删除的模型自动失效。每拍至多释放一个建行批次。
        budget = _ROW_BUILD_BATCH
        for _ in range(len(mounted)):
            if len(mounted) <= limit or not budget:
                break
            index = mounted.popleft()
            if not index.isValid():
                continue
            item = view.item(index.row())
            row = view.itemWidget(item)
            if row is None:
                continue
            if (not item.isHidden() and keep.intersects(row.geometry())) or (
                focus is not None and (focus is row or row.isAncestorOf(focus))
            ):
                mounted.append(index)
                continue
            if row.switch.isDown() or row.caps_btn.isDown():
                mounted.append(index)
                continue
            self._pending_rows.append(item)
            if reuse and view.itemDelegate().recycle(item, row):
                return row
            view.removeItemWidget(item)
            budget -= 1
        if not budget and len(mounted) > limit:
            self._schedule_row_build()
        return None

    def _build_rows_batch(self, candidates=None, rect=None):
        """按当前视口或指定的队列顺序挂载行控件，数据始终完整。"""
        # 视口路径直接给出要挂载的行，只有手动消费队列时才需要排序。
        if candidates is None and self._pending_order_dirty:
            self._pending_rows.sort(key=lambda item: (item.isHidden(), self.listWidget.row(item)))
            self._pending_order_dirty = False
        deadline = perf_counter() + _ROW_BUILD_SECONDS
        built = set()
        for item in candidates if candidates is not None else self._pending_rows[:_ROW_BUILD_BATCH]:
            built.add(id(item))
            if self.listWidget.row(item) >= 0:
                # 每次只取一个，单行超出预算时其余旧控件留给下一拍。
                row = self._trim_rows(rect, reuse=True) if rect is not None else None
                self._build_row_for(item, row)
            if perf_counter() >= deadline:
                break
        self._pending_rows = [item for item in self._pending_rows if id(item) not in built]
        if not self._pending_rows:
            if self._row_build_timer is not None:
                self._row_build_timer.stop()
            self._check_duplicates()

    def _row_of(self, name: str):
        """只查已挂载行，点击表尾开关无需读回之前的全部模型名。"""
        return next((row for row in self._mounted_widgets() if row.model_name == name), None)

    def _init_ui(self, models: list):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        # 搜索/快速添加行：显式「添加」按钮给新建一个肉眼可见的入口——只靠
        # placeholder 里「回车添加」用户找不到新建路径，且中文输入法首次回车
        # 会被候选词吞掉，按钮彻底绕开这两个坑（用户反馈「无法手动新建」）
        self.searchEdit = ChoiceSearch("搜索或添加模型", self)
        self.searchEdit.textChanged.connect(lambda _t: self._apply_filter())
        self.searchEdit.returnPressed.connect(self._on_search_return)
        self.addBtn = QPushButton("添加")
        self.addBtn.setAutoDefault(False)
        self.addBtn.setObjectName("modelAdd")
        self.addBtn.setCursor(Qt.PointingHandCursor)
        self.addBtn.setEnabled(False)
        self.addBtn.setToolTip("将输入内容作为模型名添加，可用逗号分隔多个名称")
        self.addBtn.clicked.connect(self._add_search_input)
        self.searchEdit.setToolTip("回车选中匹配的模型。没有匹配项时，回车可添加新模型。")
        # 只看启用：关闭的行直接隐藏（与搜索关键词叠加）
        self.onlyEnabledBox = CheckBox("只看启用")
        self.onlyEnabledBox.setChecked(False)
        self.onlyEnabledBox.toggled.connect(self._on_only_enabled_toggled)
        search_row = QHBoxLayout()
        search_row.setSpacing(6)
        search_row.addWidget(self.searchEdit, 1)
        search_row.addWidget(self.onlyEnabledBox)
        search_row.addWidget(self.addBtn)
        layout.addLayout(search_row)

        # 表头（opencode 表格风；列宽常量与行控件共享 → 跨行严格对齐）
        self.headerWidget = self._build_header()

        # 候选模型区（默认折叠：只显示标题行，点击展开；右侧「全部加回」一键批量）
        # 布局在主列表**上方**：获取模型列表后自动展开，新模型直接出现在眼前
        self.candidateWidget = QWidget()
        candidate_layout = QVBoxLayout(self.candidateWidget)
        candidate_layout.setContentsMargins(0, 0, 0, 0)
        candidate_layout.setSpacing(4)
        # 标题行：左侧「其他 N 个（点击展开）」+ 右侧「全部加回」（拉取几十个模型后逐个点太累）
        candidate_header = QHBoxLayout()
        candidate_header.setContentsMargins(0, 0, 0, 0)
        candidate_header.setSpacing(2)
        self._candidate_arrow = DisclosureButton(self.candidateWidget)
        self._candidate_arrow.clicked.connect(self._toggle_candidates)
        candidate_header.addWidget(self._candidate_arrow)
        self.candidate_title = QPushButton()
        self.candidate_title.setAutoDefault(False)
        self.candidate_title.setFocusPolicy(Qt.NoFocus)  # 与左侧展开箭头共用一个键盘入口
        self.candidate_title.setObjectName("candidateLink")
        self.candidate_title.setCursor(Qt.PointingHandCursor)
        self.candidate_title.clicked.connect(self._toggle_candidates)
        candidate_header.addWidget(self.candidate_title)
        candidate_header.addStretch(1)
        self.candidate_add_all = QPushButton("全部加回")
        self.candidate_add_all.setAutoDefault(False)
        self.candidate_add_all.setObjectName("candidateRestore")
        self.candidate_add_all.setCursor(Qt.PointingHandCursor)
        self.candidate_add_all.clicked.connect(self._add_all_candidates)
        candidate_header.addWidget(self.candidate_add_all)
        candidate_layout.addLayout(candidate_header)
        self.candidateList = _CandidateList()
        self.candidateList.itemClicked.connect(self._restore_candidate)
        candidate_layout.addWidget(self.candidateList)
        self._candidate_motion = DisclosureMotion(self.candidateList, self.candidateWidget.updateGeometry)
        self._candidate_motion.progressChanged.connect(self._candidate_arrow.set_progress)
        self.candidateWidget.setVisible(False)
        layout.addWidget(self.candidateWidget)
        layout.addWidget(self.headerWidget)  # 表头紧挨对应的价格和开关列

        # 主列表（行内开关启停；无拖拽、无双击编辑；高度全展开不内滚，滚动交给外层卡片）
        self.listWidget = QListWidget()
        delegate = _ModelRowDelegate(self.listWidget)
        delegate.needsRows.connect(self._schedule_row_build)
        self.listWidget.setItemDelegate(delegate)
        self.listWidget.setUniformItemSizes(True)
        self.listWidget.setSelectionBehavior(QListWidget.SelectRows)
        # 多选：Ctrl 点选 / Shift 范围选 / Ctrl+A 全选；批量启停走右键菜单
        self.listWidget.setSelectionMode(QListWidget.ExtendedSelection)
        self.listWidget.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.listWidget.itemChanged.connect(lambda _item: self._check_duplicates())
        model = self.listWidget.model()
        for signal in (model.rowsRemoved, model.modelReset, model.dataChanged):
            signal.connect(self._invalidate_filter)
        # 右键菜单：行控件上的右键也会冒泡到这里（实测能收到），但**不改选中态**，
        # 因此 _on_context_menu 自己判定位
        self.listWidget.setContextMenuPolicy(Qt.CustomContextMenu)
        self.listWidget.customContextMenuRequested.connect(self._on_context_menu)
        self._fill_rows(models)
        self._update_list_height(len(models))
        layout.addWidget(self.listWidget)
        # 过滤或批量删除后，外层滚动区要到下一次布局才会缩短。让过剩高度落在表尾，
        # 防止表头先撑高、把仍可见的结果挤出视口一帧。
        layout.addStretch(1)

        # 属性别名：候选区的前身是「被过滤模型」区，旧名仍有调用方/测试引用
        self.filteredWidget = self.candidateWidget
        self.filteredList = self.candidateList
        self.filtered_title = self.candidate_title

        self.listWidget.setFocus()

    # ── 行内启停（「模型关闭列表」）────────────────────────

    def _on_row_toggle(self, name: str, checked: bool):
        """开关切换：更新关闭集 + 行淡化（不重建整列表）"""
        if checked:
            self._disabled.discard(name)
        else:
            self._disabled.add(name)
        row = self._row_of(name)
        if row is not None:
            row._apply_state_colors()
        if self._only_enabled:
            # 只看启用开着：关掉的行立即从视野消失（用户明确要求语义干净）
            self._apply_filter()
        if self._sort_col == _SORT_ENABLED:
            # 正按启用态排序：顺序必须跟着变，否则表头箭头在扯谎
            self._apply_sort()

    # ── 批量操作（多选 + 右键菜单）───────────────────────

    def _selected_names(self) -> list:
        """当前选中行的模型名（按**列表序**，非点选序）；无选中返回空。

        不用 selectedItems()：它按选中先后返回，菜单里「(N)」与批量顺序会和用户
        看到的表格顺序不一致。
        """
        return [
            str(self.listWidget.item(i).data(Qt.UserRole) or "")
            for i in range(self.listWidget.count())
            if self.listWidget.item(i).isSelected()
        ]

    def _on_context_menu(self, pos):
        """右键菜单：启用/关闭/移除所选 + 全选/反选。

        右键落在未选中行上 → 先清空选中并只选该行（标准表格行为）；落在选中行上
        → 保持现有多选集，不破坏用户刚做的选择。
        """
        item = self.listWidget.itemAt(pos)
        if item is not None and not item.isSelected():
            self.listWidget.clearSelection()
            item.setSelected(True)
            self.listWidget.setCurrentItem(item)
        names = self._selected_names()
        n = len(names)
        menu = ActionMenu(self)
        suffix = f" ({n})" if n else ""
        act_enable = menu.addAction(f"启用所选{suffix}")
        act_enable.triggered.connect(lambda: self._batch_set_enabled(names, True))
        act_disable = menu.addAction(f"关闭所选{suffix}")
        act_disable.triggered.connect(lambda: self._batch_set_enabled(names, False))
        menu.addSeparator()
        act_remove = menu.addAction(f"移除所选{suffix}")
        # triggered(bool checked=False) 直接连 _remove_names(names) 会把 False 当
        # 名字列表传入 → TypeError: 'bool' object is not iterable，被主程序
        # excepthook 记日志后吞掉，表现为「右键点移除没反应」。必须包一层固定实参
        act_remove.triggered.connect(lambda: self._remove_names(names))
        for act in (act_enable, act_disable, act_remove):
            act.setEnabled(bool(names))
        menu.addSeparator()
        act_all = menu.addAction("全选")
        act_all.triggered.connect(self._select_all)
        act_invert = menu.addAction("反选")
        act_invert.triggered.connect(self._invert_selection)
        menu.exec_once(self.listWidget.viewport().mapToGlobal(pos))

    def _select_all(self):
        """全选（含被过滤隐藏的行？不含：setSelected 对隐藏项无效，与用户视觉一致）"""
        self.listWidget.selectAll()

    def _invert_selection(self):
        """反选：可见行取反，隐藏行不参与（用户只能反选看得见的）"""
        view = self.listWidget
        model = view.model()
        selection = QItemSelection()
        start = None
        # 按连续可见区间一次提交，保留隐藏行的原选择和当前焦点。
        count = view.count()
        for i in range(count + 1):
            if i < count and not view.isRowHidden(i):
                if start is None:
                    start = i
            elif start is not None:
                selection.select(model.index(start, 0), model.index(i - 1, 0))
                start = None
        if not selection.isEmpty():
            view.selectionModel().select(selection, QItemSelectionModel.Toggle)

    def _batch_set_enabled(self, names: list, enabled: bool):
        """批量启停：一次性改关闭集 + 逐行同步开关态（不重建列表）。

        走 row.set_enabled_state（内部 blockSignals）而非 setChecked，避免每行都
        触发 _on_row_toggle 的重复重算。
        """
        if not names:
            return
        if enabled:
            self._disabled.difference_update(names)
        else:
            self._disabled.update(names)
        targets = set(names)
        for row in self._mounted_widgets():
            if row.model_name in targets:
                row.set_enabled_state(enabled)
        if self._only_enabled:
            # 批量关掉的行立即从视野消失（与单行语义一致）
            self._apply_filter()
        if self._sort_col == _SORT_ENABLED:
            self._apply_sort()

    def _remove_names(self, names: list):
        """按名批量移出主列表（关闭态随之清除；候选区可找回）"""
        # 删除后行号改变，重新扫过已缓存的前缀，不持有被移除的 Qt 对象。
        self._price_rows.clear()
        remaining = Counter(names)
        self._disabled.difference_update(remaining)
        view = self.listWidget
        ranges = []
        removed = set()
        for i in range(view.count()):
            item = view.item(i)
            name = item.data(Qt.UserRole)
            if not remaining[name]:
                continue
            remaining[name] -= 1
            removed.add(id(item))
            if ranges and ranges[-1][1] == i:
                ranges[-1] = (ranges[-1][0], i + 1)
            else:
                ranges.append((i, i + 1))
        # removeRows 会销毁区间内的 item，先移除队列引用。倒序删除使前面的下标保持有效。
        self._pending_rows = [item for item in self._pending_rows if id(item) not in removed]
        for first, stop in reversed(ranges):
            view.model().removeRows(first, stop - first)
        if self._duplicate_names:
            self._check_duplicates()
        if self._only_enabled or self.searchEdit.text().strip():
            self._apply_filter()
        else:
            self._update_list_height(view.count())
            self._schedule_row_build()

    def set_disabled_models(self, models: list):
        """装载「模型关闭列表」（磁盘值；装载后同步各行开关态）"""
        self._disabled = {str(m) for m in (models or [])}
        for row in self._mounted_widgets():
            row.set_enabled_state(row.model_name not in self._disabled)
        if self._only_enabled:
            self._apply_filter()

    def get_disabled_models(self) -> list:
        """关闭的模型（按主列表序返回；恒为主列表子集）"""
        return [m for m in self.get_models() if m in self._disabled]

    # ── 过滤与添加 ─────────────────────────────────────────

    def _invalidate_filter(self):
        self._filter_rows = None

    def _apply_filter(self):
        """按搜索关键词 + 只看启用隐藏主列表项（仅视觉过滤，不删数据）；重算高度"""
        entered = self.searchEdit.text().strip()
        kw = entered.lower()
        only_enabled = self._only_enabled
        # 同一轮连续输入直接复用名称。排序只移动 item，不改变它对应的名称。
        if self._filter_rows is None or len(self._filter_rows) != self.listWidget.count():
            rows = []
            for i in range(self.listWidget.count()):
                item = self.listWidget.item(i)
                name = str(item.data(Qt.UserRole) or "")
                rows.append((item, name, name.lower()))
            self._filter_rows = rows
        visible = 0
        can_add = bool(entered)
        for item, name, lower in self._filter_rows:
            if name == entered:
                can_add = False
            hidden = kw not in lower or (only_enabled and name in self._disabled)
            visible += not hidden
            if item.isHidden() != hidden:
                item.setHidden(hidden)
        self.addBtn.setEnabled(can_add)
        self._update_list_height(visible)
        self._prioritize_pending_rows()

    def _prioritize_pending_rows(self):
        """按当前显示顺序建行，避免末尾的搜索结果等整张表加载完才显示。"""
        if not self._pending_rows:
            return
        self._pending_order_dirty = True
        self._schedule_row_build()

    def _on_only_enabled_toggled(self, checked: bool):
        """「只看启用」勾选变化 → 重新过滤"""
        self._only_enabled = bool(checked)
        self._apply_filter()

    def _on_search_return(self):
        """搜索时优先定位命中项，避免把输入了一半的名称存成模型。"""
        tokens = _split_model_input(self.searchEdit.text())
        if len(tokens) == 1:
            query = tokens[0].lower()
            match = None
            for index in range(self.listWidget.count()):
                item = self.listWidget.item(index)
                name = str(item.data(Qt.UserRole) or "").lower()
                if query == name:
                    match = item
                    break
                if match is None and query in name and not item.isHidden():
                    match = item
            if match is not None:
                if match.isHidden():
                    self.onlyEnabledBox.setChecked(False)
                self.listWidget.setCurrentItem(match)
                self.listWidget.setFocus()
                return
        self._add_search_input()

    def _add_search_input(self):
        """点击添加或批量粘贴时始终按完整模型名处理。"""
        tokens = _split_model_input(self.searchEdit.text())
        self.searchEdit.clear()
        if not tokens:
            return
        self._add_tokens(tokens)

    def _add_tokens(self, tokens: list) -> int:
        """批量添加模型到列表**头部**（新模型置顶，用户要求），跳过重复项。

        成功新增时滚动到顶部并选中首行（新增直接可见）。
        """
        existing = set(self._model_names())
        # 先按首次出现顺序去重，避免重复粘贴将首屏行也算入延迟队列。
        new_names = [name for name in dict.fromkeys(tokens) if name not in existing]
        added = len(new_names)
        if not added:
            return 0
        view = self.listWidget
        self._fill_rows(new_names, prepend=True)
        # 新名称已去重且和原集合不相交，已有行的重复标记不会改变。
        if self._only_enabled or self.searchEdit.text().strip():
            self._apply_filter()
        else:
            self._update_list_height(view.count())
        if self._sort_col:
            self._apply_sort()
        view.scrollToTop()
        view.setCurrentRow(0)
        return added

    def add_models(self, models: list) -> int:
        """公开入口：批量并入模型到列表头部（拉取结果直接进表，不走候选区）"""
        clean = [str(m or "").strip() for m in (models or [])]
        return self._add_tokens([m for m in clean if m])

    def _update_list_height(self, visible=None):
        """主列表高度随可见行数全部展开，不内滚（滚动交给外层编辑卡）；表头随行数显隐"""
        if visible is None:
            visible = sum(1 for i in range(self.listWidget.count()) if not self.listWidget.item(i).isHidden())
        self.searchEdit.set_match_count(visible, self.listWidget.count())
        self.listWidget.setFixedHeight(max(visible, 1) * _ROW_H + 8)
        header = getattr(self, "headerWidget", None)
        if header is not None:
            header.setVisible(self.listWidget.count() > 0)

    # ── 编辑操作 ───────────────────────────────────────────

    def hideEvent(self, event):
        if self._candidate_motion.toggling:
            self._candidate_motion.set_expanded(self._candidate_expanded, animate=False)
        super().hideEvent(event)

    def keyPressEvent(self, event):
        key = event.key()
        mods = event.modifiers()

        if key in (Qt.Key_Return, Qt.Key_Enter) and not mods:
            if self.candidate_add_all.hasFocus():
                if not event.isAutoRepeat():
                    self.candidate_add_all.click()
                return
            self._on_search_return()
            return

        if key == Qt.Key_Delete or (
            key == Qt.Key_Backspace and mods & (Qt.ControlModifier | Qt.MetaModifier)
        ):
            # Delete 是 Windows/Linux 标准键、Mac 的 fn+⌫；⌘⌫ 是 Mac 习惯
            # （Qt/macOS 默认把 Command 映射为 ControlModifier，关闭交换时
            # 为 MetaModifier）。Shift+⌫ 等组合不吞，避免误删。
            self._delete_selected()
            return

        if key == Qt.Key_V and (mods & Qt.ControlModifier):
            clipboard = self._clipboard_text()
            if clipboard:
                tokens = _split_model_input(clipboard)
                self._add_tokens(tokens)
                return
            event.ignore()
            return

        super().keyPressEvent(event)

    @staticmethod
    def _clipboard_text() -> str:
        """读剪贴板纯文本；不可用时返回空串"""
        try:
            from PyQt5.QtWidgets import QApplication

            mime = QApplication.clipboard().mimeData()
            return mime.text() if mime.hasText() else ""
        except Exception:
            return ""

    def _delete_selected(self):
        """删除选中行 = 移出「模型列表」（候选区可找回）；关闭态随之清除。

        多选时逐个删除；无选中（或仅 currentRow 非选中）时回退到当前行，
        兼容既有单选调用点与测试。
        """
        names = self._selected_names()
        if not names:
            row = self.listWidget.currentRow()
            if row < 0:
                return
            item = self.listWidget.item(row)
            names = [str(item.data(Qt.UserRole) or "")] if item is not None else []
        self._remove_names(names)

    def _check_duplicates(self):
        """重复项标红提示（不阻止操作；写回下拉时仍会自动去重）"""
        counts = Counter(self._model_names())
        self._duplicate_names = {name for name, count in counts.items() if count > 1}
        for row in self._mounted_widgets():
            row.set_duplicate(row.model_name in self._duplicate_names)

    # ── 候选区（默认折叠，点击展开）────────────────────────

    def set_candidate_models(self, models: list, folded_hint: str = "其他"):
        """设置候选模型区（默认**隐藏**，标题「{folded_hint} N 个（点击展开）」）。

        候选 = 未被加入主列表的模型（词典/远程拉取/被过滤项），点展开后可点击加回。
        """
        models = list(models or [])
        self._candidate_models = models
        self._candidate_folded_hint = folded_hint
        self._candidate_expanded = False
        self.candidateList.clear()
        self._render_candidates()
        self.candidateWidget.setVisible(bool(models))

    def _render_candidates(self, *, animate=False):
        n = len(self._candidate_models)
        expanded = self._candidate_expanded and bool(n)
        action = "收起" if expanded else "展开"
        label = f"{self._candidate_folded_hint} {n} 个"
        self.candidate_title.setText(f"{label}（点击{action}）")
        self._candidate_arrow.setAccessibleName(f"{action}候选模型，{label}")
        self._candidate_arrow.setToolTip(f"{action}候选模型")
        # 首次展开才批量装入。折返时保留同一批 item 和键盘位置。
        if expanded and not self.candidateList.count():
            self.candidateList.addItems(self._candidate_models)
        self.candidateList.updateGeometry()
        self._candidate_motion.set_expanded(expanded, animate=animate)

    def _toggle_candidates(self, _event=None):
        self._candidate_expanded = not self._candidate_expanded
        self._render_candidates(animate=True)

    def _add_all_candidates(self, _event=None):
        if self._candidate_models:
            self._add_tokens(self._candidate_models)
            self.set_candidate_models([], self._candidate_folded_hint)

    def get_candidate_models(self) -> list:
        """当前仍在候选区的模型（加回后的项会从这里移除）"""
        return list(self._candidate_models)

    def _restore_candidate(self, item):
        """点击候选项：加回主列表并从候选区移除"""
        index = self.candidateList.row(item)
        if index < 0:
            return
        name = self._candidate_models.pop(index)
        self.candidateList.takeItem(index)
        self._add_tokens([name])
        if not self._candidate_models:
            self._candidate_expanded = False
            self.candidateWidget.hide()
        self._render_candidates()

    def _restore_filtered(self, item):
        """薄别名：旧名 _restore_filtered → _restore_candidate"""
        self._restore_candidate(item)

    # 兼容旧调用点（fetch 链仍按 set_filtered_models / get_filtered_models 调用）
    def set_filtered_models(self, models: list):
        """薄别名：候选区（旧名 set_filtered_models，语义已泛化为「候选模型」）"""
        self.set_candidate_models(models, folded_hint="其他")

    def get_filtered_models(self) -> list:
        """薄别名：候选区（旧名 get_filtered_models）"""
        return self.get_candidate_models()

    def refresh_candidates(self, provider_name: str = "", fetched_models: list | None = None, expand: bool = False):
        """重建候选区数据源：词典 ∪ 已拉取 ∪ 候选区残留 − 已在主列表。

        - 词典：`get_merged_provider_models()[provider_name]`（插件声明 + models.dev）
        - 已拉取：`fetched_models`（编辑卡最近一次「获取模型列表」的结果）
        - 残留：当前候选区里还没被加回的项（重算时不能丢）
        - expand：True 时候选非空则自动展开（获取成功后免得再点一次标题）

        去重保序：词典 → 已拉取 → 残留。关闭的模型不过滤（仍可见可找回）。
        """
        in_main = set(self._model_names())
        ordered: list = []
        seen: set = set()

        def _push(name: str):
            name = str(name or "").strip()
            if not name or name in in_main or name in seen:
                return
            seen.add(name)
            ordered.append(name)

        try:
            from ..dependencies import constants

            merged = constants.get_merged_provider_models() or {}
            if provider_name and provider_name in merged:
                for m in merged[provider_name]:
                    _push(m)
        except Exception:
            pass
        for m in fetched_models or []:
            _push(m)
        for m in self._candidate_models:
            _push(m)

        from ..dependencies import provider_profiles

        kept = set(provider_profiles.recent_models([*in_main, *ordered]))
        ordered = [name for name in ordered if name in kept]
        self.set_candidate_models(ordered, folded_hint="其他")
        # set_candidate_models 会重置折叠态，展开要求在其后补（候选为空时无意义）
        if expand and ordered:
            self._candidate_expanded = True
            self._render_candidates()

    def set_models(self, models: list):
        """按输入顺序去重，重置选择与列排序；同一服务商的相同列表保留挂载行。"""
        self._cancel_price_sort()
        names = self._dedupe(models)
        # 保留已挂载行与正在构建的视口。切换服务商即使同名也必须重查能力与价格。
        if not self._provider_changed and len(names) == self.listWidget.count() and names == self.get_models():
            self.listWidget.clearSelection()
            self.listWidget.setCurrentRow(-1)
            if self._sort_col:
                self._sort_col = ""
                self._sort_desc = False
                self._refresh_header_arrows()
            return
        self._provider_changed = False
        self._mounted_rows.clear()
        self.listWidget.clear()
        # 丢弃旧分批队列（旧 item 已随 clear 失效）
        self._pending_rows.clear()
        if self._row_build_timer is not None:
            self._row_build_timer.stop()
        # 外部装载顺序即磁盘顺序：排序态重置，否则表头箭头会误导（看着排过其实没排）
        self._sort_col = ""
        self._sort_desc = False
        self._duplicate_names.clear()
        self._fill_rows(names)
        if self._only_enabled or self.searchEdit.text().strip():
            self._apply_filter()
        else:
            self._update_list_height(len(names))
        self._refresh_header_arrows()

    def _fill_rows(self, models: list, *, prepend: bool = False):
        """先插入整批数据，再挂首屏控件。否则可见列表每次插入都会重排已有的行控件。"""
        first = len(self._pending_rows)
        view = self.listWidget
        if not models:
            return
        start = 0 if prepend else view.count()
        # 一次登记整段空行，保留原行的选中、焦点与控件。填充新行时没有重名，
        # 无需反复触发 itemChanged 并重扫整表。行高由统一委托提供。
        model = view.model()
        if model is None or not model.insertRows(start, len(models)):
            raise RuntimeError("模型列表插入失败")
        with QSignalBlocker(model):
            for i, name in enumerate(models, start):
                item = view.item(i)
                assert item is not None
                item.setData(Qt.ItemDataRole.UserRole, str(name))
                self._pending_rows.append(item)
        self._invalidate_filter()
        # 首行始终立即可操作。大表的其他行先由委托绘制名称，下一拍只构建可见区。
        limit = 1 if self.isVisible() and len(models) > _DEFER_ROW_THRESHOLD else _DEFER_ROW_THRESHOLD
        for item in self._pending_rows[first : first + limit]:
            self._build_row_for(item)
        del self._pending_rows[first : first + limit]
        self._schedule_row_build()

    def _model_names(self) -> list:
        view = self.listWidget
        return [str(item.data(Qt.ItemDataRole.UserRole) or "") for i in range(view.count()) if (item := view.item(i)) is not None]

    def get_models(self) -> list:
        # 排序过程中立即保存时，同步补齐剩余价格，保证保存的顺序与用户选择一致。
        if self._price_timer.isActive():
            self._sort_rows(finish=True)
        return self._model_names()
