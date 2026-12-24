# -*- coding: utf-8 -*-
"""
悬浮提问卡片 - 支持多问题、选项标题+描述、自定义输入

触发方式：LLM 调用 question 工具
交互方式：点击选项单选/多选，分页导航，可跳过、可自定答案
"""

import time
from functools import partial
from typing import Optional

from loguru import logger
from PyQt5.QtCore import QEvent, QRectF, QVariantAnimation, QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QKeySequence, QPalette, QPainter, QPen
from PyQt5.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QShortcut,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from qfluentwidgets import ScrollArea
from app.utils.design_tokens import CardStyles, Colors, font_size_css, readable_text_on
from app.utils.scroll_tuning import install_fast_wheel
from app.utils.utils import get_font_family_css, get_icon, get_unified_font
from app.widgets.cards.card_container import CardContainer
from app.widgets.cards.floating.countdown_chip import CountdownChip
from app.widgets.hover_style_guard import style_if_changed
from app.widgets.status_dot import StatusDot

# ═══════════════════════════════════════════════════════════
# 自适应高度滚动区
# ═══════════════════════════════════════════════════════════


class _AutoHeightScrollArea(ScrollArea):
    """高度跟随内容的自适应滚动区

    短内容 → 高度 = 内容高度（不产生空白）；
    长内容 → 高度 = maximumHeight，内部滚动。
    解决普通 QScrollArea sizeHint 固定（~192px）导致短文本也占大片空白的问题。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        # 垂直改为 Preferred：布局尊重 sizeHint，不再把滚动区拉伸占满剩余空间
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

    def hasHeightForWidth(self):
        """声明支持 heightForWidth

        父布局（QVBoxLayout.heightForWidth）据此用**传入宽度**测量本区，
        而不是退回到 sizeHint 里读 viewport 的瞬时宽度——后者会随滚动条
        出现/消失跳变，是布局自激循环的根源（见 _height_for_width 注释）。
        """
        return True

    def heightForWidth(self, w):
        return self._height_for_width(w)

    def _height_for_width(self, outer_w):
        """按外层可用宽度 outer_w 计算本区高度（纯函数，无副作用）

        ⚠ 测量基准必须与"布局最终给到内容的宽度"一致，否则形成反馈环：
        viewport().width() 随滚动条出现/消失跳变 → sizeHint 变化 → 容器重排
        → 内容重排 → 滚动条状态再变 → 无限循环。实测超长问题（标题区触发
        滚动条）时 1.5s 内 CardContainer._do_expand 被调用 1.7 万次，主线程
        被布局占满，卡片内文字上下横跳。

        这里以**控件外宽**为唯一输入，内部自行扣除 frame 与"需要滚动时"的
        滚动条宽度，同一 outer_w 恒定输出同一高度 → 存在不动点 → 循环收敛。
        """
        w = self.widget()
        if w is None:
            return super().sizeHint().height()
        frame = 2 * self.frameWidth()
        sb_w = self.verticalScrollBar().sizeHint().width()
        vw = max(1, outer_w - frame)
        content_h = w.heightForWidth(vw) if w.hasHeightForWidth() else w.sizeHint().height()
        if content_h + frame > self.maximumHeight() and sb_w > 0:
            # 需要滚动：滚动条会占掉宽度 → 内容按更窄视口重排 → 更高。
            # 只迭代一次即可收敛：内容高度关于宽度单调不增，第二次迭代
            # 不会让"是否需要滚动"的结论翻转。
            vw2 = max(1, vw - sb_w)
            content_h = w.heightForWidth(vw2) if w.hasHeightForWidth() else w.sizeHint().height()
        return max(self.minimumHeight(), min(content_h + frame, self.maximumHeight()))

    def _outer_width(self) -> int:
        """测量用的控件外宽（唯一输入，不读 viewport 的瞬时宽度）

        首帧布局前 self.width() 为 0，此时不能用 super().sizeHint().width()
        兜底——它含内容全文单行宽度（wordWrap QLabel sizeHint 宽 = 全文不折行
        宽度），会污染首轮高度测量。用一个有界常量兜底即可（仅影响首轮估算，
        布局落地后 self.width() 生效）。
        """
        return self.width() if self.width() > 0 else 320

    def minimumSizeHint(self):
        # QAbstractScrollArea 默认 minimumSizeHint 含滚动条尺寸（~42px），
        # 会把短内容强行垫高，因此不复用默认值。改为返回"内容高度下限"：
        # 容器高度动画滞后 / 布局空间不足时，问题标题区是布局中唯一可被
        # 压到 0 的成员，minimumSizeHint=(0,0) 会被优先压没（标题完全不可见）。
        # 下限 = 内容高度（封顶 maximumHeight），保证问题标题区始终可见。
        # ⚠ 宽度必须返回 0：super().sizeHint().width() 会传播内容（wordWrap
        # 长文本）的全文单行宽度作为最小宽度诉求，顶层布局 SetDefaultConstraint
        # 会把主窗口强行撑宽 → 容器宽度突变 → hfw 重算 → 锁高跳变（文字抖动）。
        w = self.widget()
        if w is None:
            return QSize(0, 0)
        return QSize(0, self._height_for_width(self._outer_width()))

    def sizeHint(self):
        base = super().sizeHint()
        w = self.widget()
        if w is None:
            return base
        # 宽度同样返回 0（不参与宽度诉求，见 minimumSizeHint 注释）；
        # 本区水平策略是 Expanding，宽度由布局分配，不需要 sizeHint 表达。
        return QSize(0, self._height_for_width(self._outer_width()))


# ═══════════════════════════════════════════════════════════
# 单选选项卡片
# ═══════════════════════════════════════════════════════════


class _OptionRadioCard(QWidget):
    """单选选项卡片 — 标题 + 描述"""

    clicked = pyqtSignal()

    def __init__(self, label: str, description: str = "", parent=None):
        super().__init__(parent)
        self._label_text = label
        self._desc_text = description
        self._selected = False
        self._hovered = False
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(44)
        self._setup_ui()

    def sizeHint(self):
        """高度跟随当前宽度下的真实换行高度

        wordWrap QLabel 的 C++ sizeHint() 用固定宽度估算换行（窄宽度），
        在卡片实际较宽时严重高估（如 desc 单行却按 2-3 行算），逐级传递到
        提问卡片 sizeHint → CardContainer 锁高 → 「下一步」按钮下方大段空白。
        布局的 heightForWidth(当前宽度) 才是真实换行高度。
        """
        base = super().sizeHint()
        lay = self.layout()
        if lay is not None and lay.hasHeightForWidth():
            w = self.width()
            if w > 0:
                return QSize(base.width(), lay.heightForWidth(w))
        return base

    def _setup_ui(self):
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(10)

        self._icon = StatusDot(12, color=Colors.REALTIME_TEXT_SECONDARY, hollow=True)
        # 顶对齐 + 上边距 3px：圆点与标题行垂直居中，desc 撑高时不飘移
        self._icon.setContentsMargins(0, 3, 0, 0)
        self._icon.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        text_layout = QVBoxLayout()
        text_layout.setSpacing(2)

        self._title_label = QLabel(self._label_text)
        self._title_label.setFont(get_unified_font(11, True))
        self._title_label.setWordWrap(True)  # 长标题折行而不是撑宽/裁切
        self._title_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        self._desc_label = QLabel(self._desc_text)
        self._desc_label.setFont(get_unified_font(9))
        self._desc_label.setWordWrap(True)
        self._desc_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._desc_label.setVisible(bool(self._desc_text))

        # 文本 label 水平一律 Ignored：不参与卡片的宽度诉求。
        # wordWrap 的 QLabel sizeHint 宽度 = 全文单行宽度（可达数千 px），
        # 且会经 qSmartMinSize 变成卡片 minimumSize 宽度 → 顶层布局
        # SetDefaultConstraint 把主窗口强行撑宽 → 容器宽度突变 →
        # heightForWidth 重算 → CardContainer 锁高跳变（卡片内文字抖动）。
        # Ignored 后文本按实际分得宽度折行，卡片永远不要求额外宽度。
        self._title_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._desc_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

        text_layout.addWidget(self._title_label)
        text_layout.addWidget(self._desc_label)

        layout.addWidget(self._icon, 0, Qt.AlignTop)
        layout.addLayout(text_layout, 1)
        self._apply_style()

    def _apply_style(self):
        Colors.refresh()
        if self._selected:
            bg, border = Colors.REALTIME_TAG_BG, Colors.REALTIME_ACCENT
            rf, tf = Colors.REALTIME_ACCENT, Colors.TEXT_PRIMARY
        elif self._hovered:
            bg, border = Colors.HOVER_BG, Colors.REALTIME_TAG_BORDER
            rf, tf = Colors.REALTIME_ACCENT, Colors.REALTIME_TEXT
        else:
            bg, border = Colors.HOVER_BG, Colors.REALTIME_TAG_BORDER
            rf, tf = Colors.REALTIME_TEXT_SECONDARY, Colors.REALTIME_TEXT

        self.setStyleSheet(f"_OptionRadioCard{{background-color:{bg};border:1px solid {border};border-radius:8px;}}")
        self._icon.set_color(rf)
        self._title_label.setStyleSheet(f"color:{tf};background:transparent;")
        if self._desc_text:
            self._desc_label.setStyleSheet(f"color:{Colors.REALTIME_TEXT_SECONDARY};background:transparent;")

    def set_selected(self, s: bool):
        self._selected = s
        self._icon.set_hollow(not s)
        self._apply_style()

    def reuse(self, label: str, description: str = ""):
        """复用卡片更新内容（代替销毁重建，避免幽灵窗口）"""
        self._label_text = label
        self._desc_text = description
        self._selected = False
        self._hovered = False
        self._icon.set_hollow(True)
        self._title_label.setText(label)
        self._desc_label.setText(description)
        self._desc_label.setVisible(bool(description))
        self._apply_style()

    def enterEvent(self, e):
        self._hovered = True
        if not self._selected:
            self._apply_style()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hovered = False
        if not self._selected:
            self._apply_style()
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(e)


# ═══════════════════════════════════════════════════════════
# 多选选项卡片
# ═══════════════════════════════════════════════════════════


class _OptionCheckCard(QWidget):
    """多选选项卡片 — 标题 + 描述"""

    toggled = pyqtSignal(bool)

    def __init__(self, label: str, description: str = "", parent=None):
        super().__init__(parent)
        self._label_text = label
        self._desc_text = description
        self._checked = False
        self._hovered = False
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(44)
        self._setup_ui()

    def sizeHint(self):
        """高度跟随当前宽度下的真实换行高度（同 _OptionRadioCard）"""
        base = super().sizeHint()
        lay = self.layout()
        if lay is not None and lay.hasHeightForWidth():
            w = self.width()
            if w > 0:
                return QSize(base.width(), lay.heightForWidth(w))
        return base

    def _setup_ui(self):
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(10)

        self._icon = QLabel("□")
        self._icon.setFont(get_unified_font(13))
        self._icon.setFixedWidth(18)
        self._icon.setAlignment(Qt.AlignCenter)
        self._icon.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        text_layout = QVBoxLayout()
        text_layout.setSpacing(2)

        self._title_label = QLabel(self._label_text)
        self._title_label.setFont(get_unified_font(11, True))
        self._title_label.setWordWrap(True)  # 长标题折行而不是撑宽/裁切
        self._title_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        self._desc_label = QLabel(self._desc_text)
        self._desc_label.setFont(get_unified_font(9))
        self._desc_label.setWordWrap(True)
        self._desc_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._desc_label.setVisible(bool(self._desc_text))

        # 文本 label 水平一律 Ignored：不参与卡片的宽度诉求。
        # wordWrap 的 QLabel sizeHint 宽度 = 全文单行宽度（可达数千 px），
        # 且会经 qSmartMinSize 变成卡片 minimumSize 宽度 → 顶层布局
        # SetDefaultConstraint 把主窗口强行撑宽 → 容器宽度突变 →
        # heightForWidth 重算 → CardContainer 锁高跳变（卡片内文字抖动）。
        # Ignored 后文本按实际分得宽度折行，卡片永远不要求额外宽度。
        self._title_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._desc_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

        text_layout.addWidget(self._title_label)
        text_layout.addWidget(self._desc_label)

        layout.addWidget(self._icon, 0, Qt.AlignTop)
        layout.addLayout(text_layout, 1)
        self._apply_style()

    def _apply_style(self):
        Colors.refresh()
        if self._checked:
            bg, border = Colors.REALTIME_TAG_BG, Colors.REALTIME_ACCENT
            cf, tf = Colors.REALTIME_ACCENT, Colors.TEXT_PRIMARY
        elif self._hovered:
            bg, border = Colors.HOVER_BG, Colors.REALTIME_TAG_BORDER
            cf, tf = Colors.REALTIME_ACCENT, Colors.REALTIME_TEXT
        else:
            bg, border = Colors.HOVER_BG, Colors.REALTIME_TAG_BORDER
            cf, tf = Colors.REALTIME_TEXT_SECONDARY, Colors.REALTIME_TEXT

        self.setStyleSheet(f"_OptionCheckCard{{background-color:{bg};border:1px solid {border};border-radius:8px;}}")
        self._icon.setStyleSheet(f"color:{cf};background:transparent;")
        self._title_label.setStyleSheet(f"color:{tf};background:transparent;")
        self._desc_label.setStyleSheet(f"color:{Colors.REALTIME_TEXT_SECONDARY};background:transparent;")

    def set_checked(self, c: bool):
        self._checked = c
        self._icon.setText("☑" if c else "□")
        self._apply_style()

    def toggle(self):
        self._checked = not self._checked
        self._icon.setText("☑" if self._checked else "□")
        self._apply_style()
        self.toggled.emit(self._checked)

    def isChecked(self):
        return self._checked

    def reuse(self, label: str, description: str = ""):
        """复用卡片更新内容（代替销毁重建，避免幽灵窗口）"""
        self._label_text = label
        self._desc_text = description
        self._checked = False
        self._hovered = False
        self._icon.setText("□")
        self._title_label.setText(label)
        self._desc_label.setText(description)
        self._desc_label.setVisible(bool(description))
        self._apply_style()

    def enterEvent(self, e):
        self._hovered = True
        if not self._checked:
            self._apply_style()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hovered = False
        if not self._checked:
            self._apply_style()
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.toggle()
        super().mousePressEvent(e)


# ═══════════════════════════════════════════════════════════
# 自定义输入选项卡片
# ═══════════════════════════════════════════════════════════


class _CustomInputCard(QWidget):
    """输入自己的答案选项 — 输入框常驻显示，点击/聚焦即视为选中"""

    PLACEHOLDER = "输入你的答案..."
    activated = pyqtSignal()  # 用户主动点击选中时触发
    heightNeedsUpdate = pyqtSignal()  # 高度需要更新时触发

    MAX_INPUT_HEIGHT = 220  # 输入框最大高度
    MIN_INPUT_HEIGHT = 32  # 输入框初始单行高度（一行文字 + 内边距）

    def __init__(self, multiple: bool = False, parent=None):
        super().__init__(parent)
        self._active = False
        self._text_value = ""
        self._multiple = multiple
        self._label_text = "输入自己的答案"
        self._desc_text = self.PLACEHOLDER
        self._adjusting_height = False
        # 程序化写入文本（恢复草稿）期间禁止 textChanged 触发自动激活
        self._setting_content = False
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(44)
        self._setup_ui()

    def sizeHint(self):
        """高度跟随当前宽度下的真实换行高度（同 _OptionRadioCard）"""
        base = super().sizeHint()
        lay = self.layout()
        if lay is not None and lay.hasHeightForWidth():
            w = self.width()
            if w > 0:
                return QSize(base.width(), lay.heightForWidth(w))
        return base

    def showEvent(self, event):
        """控件变为可见时自动聚焦到文本输入框（如果处于激活态）"""
        super().showEvent(event)
        if self._active and event.isAccepted():
            from PyQt5.QtCore import QTimer

            QTimer.singleShot(0, lambda: self._text_edit.setFocus() if self.isVisible() else None)

    def _setup_ui(self):
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)

        # 关键：与选项卡片 _OptionRadioCard / _OptionCheckCard 完全相同的横向布局结构
        # 让输入框的文字起始 x 坐标跟选项标题文字（12+18+10=40px）对齐
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(12, 10, 12, 10)
        self._layout.setSpacing(10)

        # 单选：CSS 圆点（不发虚不裁切）；多选：保留字符方框体系（与 ☑ 一致）。
        # 顶对齐 + 上边距 3px 与标题行垂直居中（下方输入框撑高时圆点不飘移）。
        if self._multiple:
            self._icon = QLabel("□")
            self._icon.setFont(get_unified_font(13))
            self._icon.setAlignment(Qt.AlignTop | Qt.AlignHCenter)
        else:
            self._icon = StatusDot(12, color=Colors.REALTIME_TEXT_SECONDARY, hollow=True)
            self._icon.setContentsMargins(0, 3, 0, 0)
        self._icon.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._layout.addWidget(self._icon, 0, Qt.AlignTop)

        # 右侧：标题 + 描述/输入框（垂直布局）
        self._right_layout = QVBoxLayout()
        self._right_layout.setContentsMargins(0, 0, 0, 0)
        self._right_layout.setSpacing(4)

        self._title_label = QLabel("输入自己的答案")
        self._title_label.setFont(get_unified_font(11, True))
        self._title_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._right_layout.addWidget(self._title_label)

        # 同选项卡片：文本 label 水平 Ignored，不参与卡片宽度诉求
        # （防止长文本经 sizeHint/minimumSize 把主窗口撑宽引发锁高跳变）。
        self._title_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

        self._text_edit = QTextEdit()
        self._text_edit.setPlaceholderText(self.PLACEHOLDER)
        self._text_edit.setFont(get_unified_font(10))
        self._text_edit.setMaximumHeight(self.MAX_INPUT_HEIGHT)
        self._text_edit.setMinimumHeight(self.MIN_INPUT_HEIGHT)
        self._text_edit.setFixedHeight(self.MIN_INPUT_HEIGHT)
        self._text_edit.setLineWrapMode(QTextEdit.WidgetWidth)
        # 兜底：即使 auto-grow 临时失效，垂直滚动条也能让用户看到溢出内容
        self._text_edit.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._text_edit.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._text_edit.textChanged.connect(self._on_text_changed)
        self._text_edit.installEventFilter(self)  # 监听 Resize/Show，等布局完成后再算高度
        # QAbstractScrollArea 的鼠标事件走 viewport，不会作为 _text_edit 自身事件
        # 到达 eventFilter；点击输入框内部需靠 viewport 才能感知（选中语义见 eventFilter）
        self._text_edit.viewport().installEventFilter(self)
        # QSS color 对 QTextEdit 常不生效，用 QPalette 兜底；色值走主题 token（浅色主题下不能硬编码白字）
        pal = self._text_edit.palette()
        pal.setColor(QPalette.Text, QColor(Colors.TEXT_PRIMARY))
        self._text_edit.setPalette(pal)
        self._right_layout.addWidget(self._text_edit)

        self._layout.addLayout(self._right_layout, 1)
        self._apply_style()

    def eventFilter(self, obj, event):
        """监听 _text_edit 的 Show/Resize（高度）与 viewport 点击（选中）

        高度必须延迟到下一轮事件循环（QTimer.singleShot(0, ...)），
        因为 Resize 事件触发时 viewport().width() 还没更新好。

        选中语义：**点击输入框或打字**才算选用自定义答案，**聚焦不算**。
        聚焦可能由自动聚焦（窗口首帧、切回前台）产生，若视为选中，多选下
        用户刚取消的勾选会被下一次 FocusIn 默默复活，表现为“取消不掉”。
        viewport 独立取鼠标事件：QAbstractScrollArea 的鼠标事件走 viewport，
        不会作为 _text_edit 自身事件到达这里。
        """
        if obj is self._text_edit:
            if event.type() in (QEvent.Resize, QEvent.Show):
                QTimer.singleShot(0, self._adjust_height_to_content)
        elif obj is self._text_edit.viewport():
            if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                if not self._active:
                    self.set_active(True)
                    self.activated.emit()
        return super().eventFilter(obj, event)

    def _on_text_changed(self):
        self._text_value = self._text_edit.toPlainText()
        if not self._active and not self._setting_content:
            # 打字即视为选用自定义答案（键盘路径，无需点击）。
            # 多选取消勾选后焦点可能仍留在输入框内（取消时刻意不夺焦，避免
            # 键盘焦点悬空）；此时继续打字重新激活，避免出现“文字变了但未勾选、
            # 且不计入答案”的隐性状态。_setting_content 用于放过恢复草稿的写入。
            self.set_active(True)
            self.activated.emit()
        if self._active:
            QTimer.singleShot(0, self._adjust_height_to_content)

    def _adjust_height_to_content(self):
        """根据内容自动调整输入框高度

        双重计算策略：
        1. 优先用 QTextDocument.size()（最准确）
        2. 如果 document 还没准备好，用 fontMetrics 估算（兜底）
        3. 如果 viewport 宽度还没好，延迟 20ms 重试
        """
        if self._adjusting_height:
            return
        if not self._text_edit.isVisible():
            return

        viewport_width = self._text_edit.viewport().width()
        if viewport_width <= 0:
            # 布局未完成，延迟重试
            QTimer.singleShot(20, self._adjust_height_to_content)
            return

        # ── 策略 1：QTextDocument.size() ──
        doc = self._text_edit.document()
        doc.setTextWidth(viewport_width)
        doc_height = int(doc.size().height())

        # ── 策略 2：fontMetrics 兜底估算 ──
        # 如果 size() 返回 0（比如刚 setTextWidth 后还没重排），
        # 用 fontMetrics 根据行数和字符宽度估算
        if doc_height <= 0:
            fm = self._text_edit.fontMetrics()
            line_height = fm.lineSpacing()
            avg_char_w = max(1, fm.averageCharWidth())
            chars_per_line = max(1, viewport_width // avg_char_w)
            text = self._text_edit.toPlainText()
            if not text:
                # 空文本：一行高度（光标占位）
                doc_height = line_height
            else:
                total_lines = 0
                for line in text.split("\n"):
                    n = len(line)
                    if n == 0:
                        total_lines += 1
                    else:
                        total_lines += max(1, -(-n // chars_per_line))  # 向上取整
                doc_height = total_lines * line_height

        # padding：上下各 6px
        total_height = doc_height + 12
        new_height = max(self.MIN_INPUT_HEIGHT, min(self.MAX_INPUT_HEIGHT, total_height))

        if self._text_edit.height() != new_height:
            self._adjusting_height = True
            try:
                self._text_edit.setFixedHeight(new_height)
                self._emit_height_update()
            finally:
                self._adjusting_height = False

    def set_active(self, active: bool):
        """切换选中态：输入框常驻，此处仅更新图标与样式"""
        self._active = active
        if self._multiple:
            self._icon.setText("☑" if active else "□")
        else:
            self._icon.set_hollow(not active)
        self._apply_style()

    def _emit_height_update(self):
        """触发高度更新，让父级重新布局"""
        self.updateGeometry()
        self.heightNeedsUpdate.emit()

    def get_text(self) -> str:
        return self._text_edit.toPlainText().strip()

    def set_content(self, text: str):
        """恢复已保存的文本内容"""
        self._text_value = text
        self._setting_content = True
        try:
            self._text_edit.setPlainText(text)
        finally:
            self._setting_content = False

    def _apply_style(self):
        Colors.refresh()
        if self._active:
            bg, border = Colors.REALTIME_TAG_BG, Colors.REALTIME_ACCENT
            rf, tf = Colors.REALTIME_ACCENT, Colors.TEXT_PRIMARY
        else:
            bg, border = Colors.HOVER_BG, Colors.REALTIME_TAG_BORDER
            rf, tf = Colors.REALTIME_TEXT_SECONDARY, Colors.REALTIME_TEXT

        self.setStyleSheet(f"_CustomInputCard{{background-color:{bg};border:1px solid {border};border-radius:8px;}}")
        if self._multiple:
            self._icon.setStyleSheet(f"color:{rf};background:transparent;")
        else:
            self._icon.set_color(rf)
        self._title_label.setStyleSheet(f"color:{tf};background:transparent;")

        te_border = Colors.REALTIME_ACCENT if self._active else Colors.REALTIME_TAG_BORDER
        self._text_edit.setStyleSheet(f"""
            QTextEdit {{
                background-color: {Colors.HOVER_BG};
                color: {Colors.REALTIME_TEXT};
                border: 1px solid {te_border};
                border-radius: 6px;
                /* 左右 padding 设为 0：让文字从 x=40px 开始，跟选项标题对齐 */
                padding-top: 6px;
                padding-bottom: 6px;
                padding-left: 0px;
                padding-right: 0px;
                {get_font_family_css()} font-size: {font_size_css(10)};
            }}
            QTextEdit:focus {{ border-color: {Colors.REALTIME_ACCENT}; }}
        """)
        # 样式表 color 对 QTextEdit 不稳定，用 QPalette 兜底
        pal = self._text_edit.palette()
        pal.setColor(QPalette.Text, QColor(Colors.REALTIME_TEXT))
        pal.setColor(QPalette.Base, QColor(Colors.HOVER_BG))
        self._text_edit.setPalette(pal)

    def enterEvent(self, e):
        if not self._active:
            style_if_changed(self,
                f"_CustomInputCard{{background-color:{Colors.REALTIME_TAG_BG};border:1px solid {Colors.REALTIME_TAG_BORDER};border-radius:8px;}}"
            )
        super().enterEvent(e)

    def leaveEvent(self, e):
        if not self._active:
            self._apply_style()
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            # 点击卡片任意位置 → 激活自定义输入。
            # 不能只靠 FocusIn：焦点可能已在本输入框（如选选项后焦点未离开），
            # setFocus 是 no-op 不产生 FocusIn，会导致图标点了没反应。
            if self._active and self._multiple:
                # 多选：再次点击卡片（输入框以外区域）取消选择。
                # 单选不在此取消——单选取消由点其它选项完成（互斥语义）。
                # 取消分支刻意不调 setFocus：否则 FocusIn 立刻把激活态复活。
                self.set_active(False)
            else:
                if not self._active:
                    self.set_active(True)
                    self.activated.emit()
                self._text_edit.setFocus()
        super().mousePressEvent(e)


# ═══════════════════════════════════════════════════════════
# 主提问卡片
# ═══════════════════════════════════════════════════════════


class QuestionFloatingWidget(QWidget):
    """悬浮提问卡片，支持多问题分页"""

    answered = pyqtSignal(str)
    cancelled = pyqtSignal()
    previewRequested = pyqtSignal(object)
    heightChanged = pyqtSignal()
    # 翻页信号(index, total)：超时策略按「每题独立计时」消费，翻页即重置倒计时
    questionChanged = pyqtSignal(int, int)
    # 用户焦点进出：True=用户正在卡片上交互（宿主转给超时策略暂停倒计时），False=离开继续
    userFocusChanged = pyqtSignal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._questions = []
        self._current_index = 0
        self._answers = {}
        self._option_widgets = []
        self._custom_input_widget = None
        self._show_custom_input = True
        self._preview_payload = None
        self._collapsed = False
        # 倒计时：剩余秒数（None = 不显示徽标）+ 1Hz 刷新定时器
        self._countdown_left: Optional[int] = None
        self._countdown_timer: Optional[QTimer] = None
        # 用户焦点追踪：程序自动聚焦（弹卡/翻页后的默认 Focus）不算用户焦点
        self._user_focused = False
        self._suppress_focus_probe = 0
        self._app_event_filter_on = False
        # 同一次 MouseButtonPress 沿父链传播的识别（sip 指针 + 时间戳）
        self._last_press_eid = 0
        self._last_press_ts = 0.0
        self._last_press_inside = False
        app = QApplication.instance()
        if app is not None:
            app.focusChanged.connect(self._on_app_focus_changed)
        # 高度通知合并标志（见 _emit_height_changed）
        self._height_emit_pending = False
        # 高度严格跟随内容：即使容器处于 dock 模式（高度由 QSplitter 分配、
        # 默认不随内容收缩），也锁定容器高度 = 卡片 sizeHint，
        # 避免"容器比内容高 → 卡片内部/底部出现空白"。
        self.setProperty("followContent", True)
        # 声明跳过容器 200ms 展开/折叠动画：自定义输入框增高时高度变化经
        # heightChanged 触发容器 _do_expand，动画期间容器高度滞后于卡片实际
        # 高度，QVBoxLayout 空间不足会优先把问题标题区压没。跳过动画让容器
        # 高度直接 snap 到目标值，消除滞后窗口期。
        self.setProperty(CardContainer.NO_ANIMATION_PROP, True)
        # 自定义 QWidget 子类不设 WA_StyledBackground 时，QSS 写的背景/边框/圆角
        # 一行都不会绘制（见 CardStyles.floating 说明）。
        self.setAttribute(Qt.WA_StyledBackground, True)
        self._setup_ui()

    def showEvent(self, event):
        """控件变为可见时自动聚焦到下一步按钮，并在首帧布局完成后重算高度

        卡片首次显示时容器/卡片宽度可能尚未稳定（dock splitter 动画分配尺寸中），
        导致 sizeHint/heightForWidth 用错误宽度估算高度、被 CardContainer 锁高，
        出现内容抖动；resize 后宽度稳定才修正。此处于布局完成后（width 已定）
        主动重算一次，纠正首帧错锁。
        """
        super().showEvent(event)
        app = QApplication.instance()
        if app is not None and not self._app_event_filter_on:
            app.installEventFilter(self)
            self._app_event_filter_on = True
        if event.isAccepted() and self._questions:
            from PyQt5.QtCore import QTimer

            # 延迟到布局完成后聚焦，确保按钮在正确位置（程序聚焦不算用户焦点）
            QTimer.singleShot(0, self._focus_default_button)
            # 首帧布局完成后强制重算高度，纠正因宽度未定导致的锁高抖动
            QTimer.singleShot(0, self._resync_height_on_show)

    def hideEvent(self, event):
        """隐藏时拆除应用级过滤并清掉用户焦点（隐藏中不可能有用户焦点）。"""
        app = QApplication.instance()
        if app is not None and self._app_event_filter_on:
            app.removeEventFilter(self)
            self._app_event_filter_on = False
        self._set_user_focused(False)
        super().hideEvent(event)

    # ── 用户焦点追踪（宿主超时策略据此暂停/恢复倒计时）──

    def _set_user_focused(self, active: bool) -> None:
        active = bool(active)
        if active == self._user_focused:
            return
        self._user_focused = active
        self.userFocusChanged.emit(active)

    def _is_focus_inside(self, obj) -> bool:
        """obj 是否为本卡片自身或其子孙控件（焦点在卡片区域内）。"""
        if not isinstance(obj, QWidget):
            return False
        try:
            return obj is self or self.isAncestorOf(obj)
        except Exception:  # noqa: BLE001 - 析构中的包装对象
            return False

    def _window_active(self) -> bool:
        win = self.window()
        if win is None or win is self:
            return True
        try:
            return bool(win.isActiveWindow())
        except Exception:  # noqa: BLE001
            return False

    def _track_click_press(self, obj, event) -> None:
        """鼠标按下：按「首次命中的控件」判定点在卡内还是卡外。

        一次 press 若未被接受会沿父链传播到卡外祖先容器（BottomCardContainer 等），
        同一事件反复进 eventFilter。若每跳都按当前 obj 判，「点选项」会被后续传播
        的卡外那几跳误判成点卡外，把刚设上的用户焦点立刻清掉（表现为点选项没反应、
        只有点输入框才停表）。所以同一事件按 sip 指针 + 短时间窗只认第一跳。
        """
        inside = self._is_focus_inside(obj)
        try:
            from PyQt5 import sip

            eid = int(sip.unwrapinstance(event))
        except Exception:  # noqa: BLE001 - 拿不到事件指针时退化为逐跳判定
            eid = 0
        now = time.monotonic()
        if eid and eid == self._last_press_eid and now - self._last_press_ts < 0.03:
            inside = self._last_press_inside
        else:
            self._last_press_eid = eid
            self._last_press_ts = now
            self._last_press_inside = inside
        if inside:
            self._set_user_focused(True)
        elif self._user_focused:
            self._set_user_focused(False)

    def _on_app_focus_changed(self, old, new) -> None:
        """应用焦点变化：外部焦点进入卡片才算用户焦点（自动聚焦走抑制）。"""
        if not self.isVisible():
            return
        if new is None:
            # 焦点被清空（new=None）不是用户离开：真实鼠标点在卡内不可聚焦控件（选项等）
            # 时 Qt 会 clearFocus 当前焦点控件。若当失焦清掉，会出现「点选项刚暂停又被
            # 恢复，只有点输入框才停表」。真正的离开由卡外 MouseButtonPress / 窗口失活 /
            # 焦点移到卡外控件（new 非 None）分别处理；窗口已不活跃时兜底清掉。
            if not self._window_active():
                self._set_user_focused(False)
            return
        inside_new = self._is_focus_inside(new)
        if not inside_new:
            self._set_user_focused(False)
            return
        if old is None or self._is_focus_inside(old):
            # 无旧焦点（窗口初始激活时 Qt 给的首选控件焦点，程序行为）或卡内互转：不算新获焦
            return
        if self._suppress_focus_probe or not self._window_active():
            return
        self._set_user_focused(True)

    def _focus_default_button(self) -> None:
        """把键盘焦点放到「下一步/提交」按钮；程序自动聚焦不得算作用户焦点。"""
        if not self.isVisible():
            return
        self._suppress_focus_probe += 1
        try:
            self._next_btn.setFocus()
        finally:
            self._suppress_focus_probe -= 1

    def _resync_height_on_show(self):
        """首帧显示后、布局稳定时强制重算高度（消除显示瞬间抖动）

        与 resizeEvent / show_question 的重算互补：本方法在 showEvent 之后
        （此时控件已可见、width 已确定）触发，纠正 show_question 早于 show
        调用时首帧宽度未定造成的错锁。
        """
        if not self.isVisible():
            return
        self.updateGeometry()
        self._emit_height_changed()

    def _setup_ui(self):
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(10, 2, 10, 2)
        main_layout.setSpacing(2)

        # ── 顶栏 ──
        self._header_widget = QWidget()
        self._header_widget.setCursor(Qt.PointingHandCursor)
        self._header_widget.setFixedHeight(24)
        self._header_widget.installEventFilter(self)
        header = QHBoxLayout(self._header_widget)
        header.setSpacing(4)
        header.setContentsMargins(0, 0, 0, 0)

        self._collapse_btn = QPushButton()
        self._collapse_btn.setIcon(get_icon("折叠"))
        self._collapse_btn.setIconSize(QSize(16, 16))
        self._collapse_btn.setFixedSize(24, 24)
        self._collapse_btn.setCursor(Qt.PointingHandCursor)
        self._collapse_btn.setToolTip("折叠问题")
        self._collapse_btn.setStyleSheet("""
            QPushButton {
                background: transparent;
                border: none;
                border-radius: 4px;
            }
            QPushButton:hover {
                background: rgba(255,255,255,0.1);
            }
        """)
        self._collapse_btn.clicked.connect(self._toggle_collapse)
        header.addWidget(self._collapse_btn)

        self._page_label = QLabel("")
        self._page_label.setFont(get_unified_font(10))
        self._page_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        header.addWidget(self._page_label)
        header.addStretch()

        # 倒计时徽标（右上角）：宿主经 question.control 驱动，start 前不可见
        self._countdown_chip = CountdownChip(self)
        header.addWidget(self._countdown_chip)

        main_layout.addWidget(self._header_widget)

        # ── 问题标题（按内容动态高度，上限自适应） ──
        self._question_scroll = _AutoHeightScrollArea()
        self._question_scroll.setWidgetResizable(True)
        install_fast_wheel(self._question_scroll)
        self._question_scroll.setMaximumHeight(280)
        self._question_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._question_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._question_scroll.viewport().setAutoFillBackground(False)
        self._question_scroll.setStyleSheet("""
            QScrollArea {
                background: transparent;
                border: none;
            }
            QScrollArea > QWidget#qt_scrollarea_viewport {
                background: transparent;
            }
            QScrollBar:vertical {
                background: transparent;
                width: 4px;
                margin: 0;
            }
            QScrollBar::handle:vertical {
                background: rgba(255,255,255,0.25);
                border-radius: 2px;
                min-height: 20px;
            }
            QScrollBar::handle:vertical:hover {
                background: rgba(255,255,255,0.4);
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
                height: 0;
            }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
                background: transparent;
            }
        """)

        self._question_label = QLabel("")
        self._question_label.setFont(get_unified_font(12, True))
        self._question_label.setWordWrap(True)
        self._question_label.setMinimumHeight(24)
        self._question_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._question_label.installEventFilter(self)  # 内容/宽度变化 → 重算自适应高度
        self._question_scroll.setWidget(self._question_label)
        main_layout.addWidget(self._question_scroll)

        # ── 提示 ──
        self._hint_label = QLabel("")
        self._hint_label.setFont(get_unified_font(9))
        self._hint_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        main_layout.addWidget(self._hint_label)

        # ── 选项区（直接布局，随内容自然展开） ──
        self._options_container = QWidget()
        self._options_container.setStyleSheet("background: transparent;")
        self._options_container.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        self._options_layout = QVBoxLayout(self._options_container)
        self._options_layout.setContentsMargins(0, 0, 0, 0)
        self._options_layout.setSpacing(6)
        main_layout.addWidget(self._options_container)

        # ── 底栏 ──
        self._footer_widget = QWidget()
        self._footer_widget.setStyleSheet("background: transparent;")
        footer = QHBoxLayout(self._footer_widget)
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(8)

        self._ignore_btn = QPushButton("忽略")
        self._ignore_btn.setCursor(Qt.PointingHandCursor)
        self._ignore_btn.setFont(get_unified_font(10))
        self._ignore_btn.clicked.connect(self._on_ignore)
        self._ignore_btn.setStyleSheet(f"""
            QPushButton {{ color: {Colors.TEXT_SECONDARY}; background: transparent; border: none; padding: 6px 0; }}
            QPushButton:hover {{ color: {Colors.TEXT_SECONDARY_HOVER}; }}
        """)

        self._preview_btn = QPushButton("预览参数")
        self._preview_btn.setFixedHeight(26)
        self._preview_btn.setCursor(Qt.PointingHandCursor)
        self._preview_btn.setFont(get_unified_font(10))
        self._preview_btn.clicked.connect(self._on_preview)
        self._preview_btn.setVisible(False)
        # 🛠️ 跟随主题：原本硬编码 rgba(255,255,255,...) 在浅色主题（crema 等
        # realtime_bg 偏浅 + REALTIME_TAG_BG 浅黄）下变成"白字淡黄底"不可读。
        # 改用 REALTIME_TEXT，深色主题=浅色字，浅色主题=深色字，与卡片整体配色一致。
        self._preview_btn.setStyleSheet(f"""
            QPushButton {{ color: {Colors.REALTIME_TEXT}; background: {Colors.REALTIME_TAG_BG}; border: none; border-radius: 6px; padding: 0 14px; }}
            QPushButton:hover {{ color: {Colors.REALTIME_TEXT}; background: {Colors.CARD_BG_SOLID}; }}
        """)

        self._back_btn = QPushButton("返回")
        self._back_btn.setFixedHeight(26)
        self._back_btn.setCursor(Qt.PointingHandCursor)
        self._back_btn.setFont(get_unified_font(10))
        self._back_btn.clicked.connect(self._on_back)
        self._back_btn.setStyleSheet(f"""
            QPushButton {{ color: {Colors.TEXT_SECONDARY}; background: {Colors.HOVER_BG}; border: none; border-radius: 6px; padding: 0 14px; }}
            QPushButton:hover {{ color: {Colors.TEXT_PRIMARY}; background: {Colors.SELECTED_BG}; }}
        """)

        self._next_btn = QPushButton("下一步")
        self._next_btn.setFixedHeight(26)
        self._next_btn.setCursor(Qt.PointingHandCursor)
        self._next_btn.setFont(get_unified_font(10, True))
        self._next_btn.clicked.connect(self._on_next)
        self._next_btn.setStyleSheet(f"""
            QPushButton {{ background-color: {Colors.CARD_BG.format(alpha=180)}; color: {Colors.TEXT_PRIMARY}; border: none; border-radius: 6px; padding: 0 18px; font-weight: bold; }}
            QPushButton:hover {{ background-color: {Colors.CARD_BG_SOLID}; }}
        """)

        footer.addWidget(self._ignore_btn)
        footer.addStretch()
        footer.addWidget(self._back_btn)
        footer.addWidget(self._preview_btn)
        footer.addWidget(self._next_btn)

        main_layout.addWidget(self._footer_widget)

        # 尾部占位（stretch 因子 = 0，不吸收剩余空间）：
        # 与 follow_content 协议协同保证容器高度 = 卡片 sizeHint → 不再产生
        # 「下一步」按钮下方的空白。CardContainer 在 follow_content 分支同时锁
        # min/max 到 natural_h 并显式 _restore_dock_size 让 splitter 实际分配
        # 也匹配；这里不再用 addStretch(1) 兜底，避免锁定失败时拉伸内容样式错乱
        # 被掩盖。占位仅作为视觉收尾，sizeHint 仍 = 内容累加（不含此 stretch）。
        main_layout.addStretch(0)

        self._apply_card_style()
        self._setup_shortcuts()

    def _apply_card_style(self):
        Colors.refresh()        # 旧写的 border-radius: 8px 8px 0 0 是 CSS 四值简写，Qt QSS 不认（只支持
        # 单值或四个 border-*-radius 单角属性），圆角实际也未生效。
        self.setStyleSheet(CardStyles.floating("QuestionFloatingWidget"))
        self._question_label.setStyleSheet(f"color:{Colors.REALTIME_TEXT};background:transparent;")
        self._hint_label.setStyleSheet(f"color:{Colors.REALTIME_TEXT_SECONDARY};background:transparent;")
        if hasattr(self, "_ignore_btn") and self._ignore_btn:
            self._ignore_btn.setStyleSheet(f"""
                QPushButton {{ color: {Colors.TEXT_SECONDARY}; background: transparent; border: none; padding: 6px 0; }}
                QPushButton:hover {{ color: {Colors.TEXT_SECONDARY_HOVER}; }}
            """)
        if hasattr(self, "_back_btn") and self._back_btn:
            self._back_btn.setStyleSheet(f"""
                QPushButton {{ color: {Colors.TEXT_SECONDARY}; background: {Colors.HOVER_BG}; border: none; border-radius: 6px; padding: 0 14px; }}
                QPushButton:hover {{ color: {Colors.TEXT_PRIMARY}; background: {Colors.SELECTED_BG}; }}
            """)
        if hasattr(self, "_next_btn") and self._next_btn:
            self._next_btn.setStyleSheet(f"""
                QPushButton {{ background-color: {Colors.CARD_BG.format(alpha=180)}; color: {Colors.TEXT_PRIMARY}; border: none; border-radius: 6px; padding: 0 18px; font-weight: bold; }}
                QPushButton:hover {{ background-color: {Colors.CARD_BG_SOLID}; }}
            """)

    def refresh_style(self):
        """刷新样式（主题/深浅切换时调用）"""
        self._apply_card_style()

    def eventFilter(self, obj, event):
        etype = event.type()
        # ── 用户焦点追踪（宿主超时策略据此暂停/恢复倒计时）──
        # 点击/键盘落在卡片范围内 → 用户开始操作卡片；点在卡外或窗口失活 → 用户离开。
        if etype == QEvent.MouseButtonPress:
            if self.isVisible():
                self._track_click_press(obj, event)
        elif etype == QEvent.KeyPress:
            if self.isVisible() and not self._user_focused and self._is_focus_inside(obj):
                self._set_user_focused(True)
        elif etype == QEvent.WindowDeactivate:
            if obj is self.window() and self._user_focused:
                self._set_user_focused(False)
        elif etype == QEvent.ApplicationDeactivate:
            if self._user_focused:
                self._set_user_focused(False)
        # 窗口 resize → 动态更新各区域最大高度
        if etype == QEvent.Resize and obj is self.window() and obj is not None:
            self._update_dynamic_heights()
            return False
        # 问题文本内容 / 宽度变化 → 重算滚动区自适应高度，通知容器重排
        # （getattr 防御：eventFilter 安装早于 _question_label 创建）
        if getattr(self, "_question_label", None) is obj and etype in (
            QEvent.Resize,
            QEvent.LayoutRequest,
        ):
            self._sync_question_area()
            return False
        if obj is self._header_widget and etype == QEvent.MouseButtonPress:
            self._toggle_collapse()
            return True
        return super().eventFilter(obj, event)

    def resizeEvent(self, event):
        """卡片自身宽度变化 → 通知容器重算高度

        选项描述（wordWrap）在宽度变化后换行数改变 → 卡片真实高度改变，
        但布局 sizeHint 缓存不会自动失效、也没有信号通知 CardContainer。
        不处理会导致容器锁在旧高度：变宽后底部留白 / 变窄后内容被压。
        仅宽度变化时触发（高度变化由 heightChanged 其它路径处理，避免
        容器动画与自身 resize 互相干扰）。
        """
        super().resizeEvent(event)
        new_w = event.size().width()
        if new_w != getattr(self, "_last_layout_width", -1):
            self._last_layout_width = new_w
            self.updateGeometry()
            self._emit_height_changed()

    def heightForWidth(self, w):
        """按宽度 w 计算真实内容高度

        CardContainer 在 follow_content 分支显式调用此方法（而非布局 sizeHint）
        来锁定容器高度：C++ 布局 sizeHint 受 wordWrap QLabel 高估影响，
        heightForWidth 按真实宽度换行，返回准确高度。
        """
        lay = self.layout()
        if lay is not None:
            return lay.heightForWidth(w)
        return super().heightForWidth(w)

    def keyPressEvent(self, event):
        """键盘快捷键：Enter/数字键选选项（不在文本输入框时生效）"""
        key = event.key()
        mods = event.modifiers()
        # Ctrl+Enter → 下一步（已在 QShortcut 中捕获，此处兜底）
        if mods & Qt.ControlModifier and key in (Qt.Key_Return, Qt.Key_Enter):
            self._on_next()
            return
        # 纯 Enter → 下一步（焦点不在 QTextEdit 时才到达此处）
        if not mods and key in (Qt.Key_Return, Qt.Key_Enter):
            self._on_next()
            return
        # 数字键 1-9 → 选择对应序号选项
        if not mods and Qt.Key_1 <= key <= Qt.Key_9:
            self._select_option_by_digit(key - Qt.Key_0)
            return
        super().keyPressEvent(event)

    def _select_option_by_digit(self, digit: int):
        """按数字键选择对应序号的可见选项（1 → 第一个选项）"""
        idx = digit - 1
        if idx < 0 or idx >= len(self._option_widgets):
            return
        w = self._option_widgets[idx]
        if not w.isVisible():
            return
        if isinstance(w, _OptionCheckCard):
            w.toggle()
        else:
            self._on_radio_selected(w)

    def _update_dynamic_heights(self):
        """根据窗口高度动态调整问题标题区的最大高度

        短内容自然展开（≤ sizeHint），长内容在窗口比例的合理阈值内滚动，
        避免硬编码值在小窗口溢出 / 大窗口浪费。
        """
        win = self.window()
        win_h = win.height() if win is not None else 800
        # 问题标题：窗口 30%，夹紧 [40, 320]
        q_max = max(40, min(int(win_h * 0.30), 320))
        self._question_scroll.setMaximumHeight(q_max)

    def _emit_height_changed(self):
        """合并同一轮事件循环内的多次 heightChanged（防布局自激循环）

        卡片有多个高度通知源（问题区重排 / 选项区变化 / 卡片 resize /
        自定义输入框增高 / 折叠切换），同一帧内叠加会逼迫 CardContainer
        连续 _do_expand，每次都重排整条布局链。合并成一次后，容器每轮
        最多展开一次，配合 _AutoHeightScrollArea 的确定性测量即可收敛。
        """
        if self._height_emit_pending:
            return
        self._height_emit_pending = True
        QTimer.singleShot(0, self._flush_height_changed)

    def _flush_height_changed(self):
        self._height_emit_pending = False
        self.heightChanged.emit()

    def _sync_question_area(self):
        """问题区高度跟随内容：短内容收缩、长内容限高滚动

        仅在期望高度（sizeHint）与实际高度不一致时触发重排，
        避免 QLabel Resize 级联 → 容器 _do_expand → 再 Resize 的无限循环。
        """
        sc = self._question_scroll
        want_h = sc.sizeHint().height()
        if want_h != sc.height():
            sc.updateGeometry()
            self._emit_height_changed()

    def _toggle_collapse(self):
        """折叠/展开提问卡片，仅保留顶栏"""
        self._collapsed = not self._collapsed
        visible = not self._collapsed
        self._question_scroll.setVisible(visible)
        self._hint_label.setVisible(visible)
        self._options_container.setVisible(visible)
        self._footer_widget.setVisible(visible)
        self._collapse_btn.setIcon(get_icon("展开" if self._collapsed else "折叠"))
        self._collapse_btn.setToolTip("展开问题" if self._collapsed else "折叠问题")
        self._emit_height_changed()

    def _setup_shortcuts(self):
        """设置键盘快捷键"""
        # Esc → 忽略（WidgetWithChildrenShortcut 确保在子控件聚焦时也生效）
        sc_esc = QShortcut(QKeySequence(Qt.Key_Escape), self)
        sc_esc.setContext(Qt.WidgetWithChildrenShortcut)
        sc_esc.activated.connect(self._on_ignore)

        # Ctrl+Enter / Ctrl+Return → 下一步/提交（文本输入框中也可用）
        sc_ctrl_ret = QShortcut(QKeySequence("Ctrl+Return"), self)
        sc_ctrl_ret.setContext(Qt.WidgetWithChildrenShortcut)
        sc_ctrl_ret.activated.connect(self._on_next)
        sc_ctrl_ent = QShortcut(QKeySequence("Ctrl+Enter"), self)
        sc_ctrl_ent.setContext(Qt.WidgetWithChildrenShortcut)
        sc_ctrl_ent.activated.connect(self._on_next)

    # ────────────── 公开接口 ──────────────

    def show_question(self, questions: list, show_custom_input: bool = True, preview_payload=None):
        self._questions = questions if isinstance(questions, list) else []
        self._current_index = 0
        self._answers = {}
        self._show_custom_input = show_custom_input
        self._preview_payload = preview_payload
        # 每次新提问重置倒计时：宿主的超时策略重新下发才显示
        self.stop_countdown()
        self._set_user_focused(False)
        # 新问题进来时自动展开
        if self._collapsed:
            self._toggle_collapse()
        # 安装窗口 resize 监听（只一次）
        win = self.window()
        if win is not None and win is not self and not getattr(self, "_win_filtered", False):
            win.installEventFilter(self)
            self._win_filtered = True
        self._update_dynamic_heights()
        self._render_current()
        # 强制几何重新计算，确保 _options_container 的 sizeHint 反映最新内容
        # 避免 CardContainer._do_expand 读到过期的 sizeHint 而跳过展开
        self.updateGeometry()
        self._emit_height_changed()

    def clear(self):
        self._questions = []
        self._current_index = 0
        self._answers = {}
        self._preview_payload = None
        self._preview_btn.setVisible(False)
        self.stop_countdown()
        self._set_user_focused(False)
        self._full_clear_options()
        self.setVisible(False)

    def _on_preview(self):
        if self._preview_payload is not None:
            self.previewRequested.emit(self._preview_payload)

    # ────────────── 工具方法 ──────────────

    @staticmethod
    def _extract_label_desc(opt) -> tuple:
        """从选项数据中提取 (label, description)"""
        desc = opt.get("description", "") if isinstance(opt, dict) else ""
        if isinstance(opt, dict):
            # 稳健推导 label：label > name > text > value > title > description > str(opt)
            label = opt.get("label")
            if not label:
                for key in ("name", "text", "value", "title"):
                    label = opt.get(key)
                    if label:
                        break
            if not label:
                if desc and len(opt) <= 1:
                    label = desc
                    desc = ""  # 避免重复
                else:
                    desc = ""
                    for v in opt.values():
                        if isinstance(v, str):
                            label = v
                            break
                    if not label:
                        label = str(opt)
        else:
            label, desc = str(opt), ""
        return label, desc

    # ────────────── 渲染（widget 复用，避免幽灵窗口）──────────────

    def _render_current(self):
        self._recycle_options()
        self._apply_card_style()

        total = len(self._questions)
        if total == 0:
            self._on_ignore()
            return

        # 刷新按钮主题色
        # 前景按底亮度自适应：真黑主题 REALTIME_ACCENT = 纯白，硬编码白字会白底白字
        Colors.refresh()
        self._next_btn.setStyleSheet(f"""
            QPushButton {{ background-color: {Colors.REALTIME_ACCENT}; color: {readable_text_on(Colors.REALTIME_ACCENT)}; border: none; border-radius: 6px; padding: 0 18px; font-weight: bold; }}
            QPushButton:hover {{ background-color: {Colors.REALTIME_BORDER}; color: {readable_text_on(Colors.REALTIME_BORDER)}; }}
        """)

        q_data = self._questions[self._current_index]
        if not isinstance(q_data, dict):
            logger.warning(f"[QuestionWidget] q_data 不是 dict: {type(q_data)}, 跳过渲染")
            self._on_ignore()
            return
        question_text = q_data.get("question", "")
        options = q_data.get("options", [])
        multiple = q_data.get("multiple", False)
        if not isinstance(options, list):
            options = []

        self._page_label.setText(f" {self._current_index + 1} / {total} ")
        self._page_label.setStyleSheet(f"""
            color:{Colors.REALTIME_ACCENT};
            background:{Colors.REALTIME_TAG_BG};
            border:1px solid {Colors.REALTIME_ACCENT};
            border-radius:10px;
            padding:1px 8px;
        """)

        self._question_label.setText(question_text)

        self._hint_label.setText(
            "☑ 选择所有适用的选项（可多选）" if multiple and options else "👆 选择一个答案" if options else ""
        )

        # ── 复用 option widgets（不销毁重建） ──
        count = len(options)
        expected_type = _OptionCheckCard if multiple else _OptionRadioCard

        # 如果类型变了（multiple 前后不一致），只能全部重建
        if self._option_widgets and not isinstance(self._option_widgets[0], expected_type):
            self._full_clear_options()

        # 确保 pool 数量足够
        while len(self._option_widgets) < count:
            if multiple:
                card = _OptionCheckCard("", "", self._options_container)
            else:
                card = _OptionRadioCard("", "", self._options_container)
                card.clicked.connect(partial(self._on_radio_selected, card))
            self._options_layout.addWidget(card)
            self._option_widgets.append(card)

        # 更新已有 widget 的内容
        for i, opt in enumerate(options):
            label, desc = self._extract_label_desc(opt)
            self._option_widgets[i].reuse(label, desc)
            self._option_widgets[i].setVisible(True)

        # 隐藏多余 widget
        for i in range(count, len(self._option_widgets)):
            self._option_widgets[i].setVisible(False)

        # ── 自定义输入 ──
        if self._show_custom_input:
            self._custom_input_widget = _CustomInputCard(multiple, self._options_container)
            if not multiple:
                self._custom_input_widget.activated.connect(self._on_custom_input_activated)
            self._custom_input_widget.heightNeedsUpdate.connect(self._on_options_height_changed)
            self._options_layout.addWidget(self._custom_input_widget)

        # 恢复已保存答案
        saved = self._answers.get(self._current_index)
        if saved:
            self._restore_answer(saved)

        self._update_footer(total)
        # 新一页重新起算：清掉上一页遗留的「用户焦点暂停」（翻页即重新计时）
        self._set_user_focused(False)
        # 翻页/首次渲染完成：通知宿主重置每题计时（超时策略逐题独立）
        self.questionChanged.emit(self._current_index, total)
        # 自动聚焦到下一步按钮，键盘操作立即可用
        # ★ 仅在可见时聚焦——否则 QStackedWidget 隐藏页的 setFocus()
        #   会从当前活动 Tab 的输入框窃取焦点（Tab 模式 bug）。
        if self.isVisible():
            self._focus_default_button()

    def _update_footer(self, total: int):
        is_first = self._current_index == 0
        is_last = self._current_index == total - 1
        self._back_btn.setVisible(not is_first)
        self._preview_btn.setVisible(self._preview_payload is not None)
        self._next_btn.setText("提交" if is_last else "下一步")

    def _on_radio_selected(self, card):
        for w in self._option_widgets:
            if isinstance(w, _OptionRadioCard):
                w.set_selected(w is card)
        if self._custom_input_widget:
            self._custom_input_widget.set_active(False)

    def _on_custom_input_activated(self):
        """单选模式下自定义输入被选中，取消其他选项"""
        for w in self._option_widgets:
            if hasattr(w, "set_selected"):
                w.set_selected(False)

    def _on_options_height_changed(self):
        """选项区域高度变化时，更新卡片高度"""
        self._emit_height_changed()

    def _recycle_options(self):
        """仅隐藏 old option widgets（不销毁），供下次 _render_current 复用"""
        for w in self._option_widgets:
            w.setVisible(False)
        if self._custom_input_widget:
            self._custom_input_widget.heightNeedsUpdate.disconnect()
            self._custom_input_widget.setVisible(False)  # 先隐藏，防止 ghost
            self._options_layout.removeWidget(self._custom_input_widget)
            self._custom_input_widget.deleteLater()
            self._custom_input_widget = None

    def _full_clear_options(self):
        """完全销毁所有 option widgets（类型变更时使用）"""
        for w in self._option_widgets:
            w.setVisible(False)
            self._options_layout.removeWidget(w)
            w.deleteLater()
        self._option_widgets = []
        if self._custom_input_widget:
            self._custom_input_widget.heightNeedsUpdate.disconnect()
            self._custom_input_widget.setVisible(False)
            self._options_layout.removeWidget(self._custom_input_widget)
            self._custom_input_widget.deleteLater()
            self._custom_input_widget = None

    def _get_selected_options(self) -> list:
        results = []
        for w in self._option_widgets:
            if not w.isVisible():
                continue
            if hasattr(w, "_selected") and w._selected:
                results.append({"label": w._label_text, "description": w._desc_text})
            elif hasattr(w, "isChecked") and w.isChecked():
                results.append({"label": w._label_text, "description": w._desc_text})
        return results

    def _get_custom_input_text(self) -> str:
        """计入答案的自定义文本：仅激活态（草稿不丢但也不盲提交）"""
        if self._custom_input_widget and self._custom_input_widget._active:
            return self._custom_input_widget.get_text()
        return ""

    def _save_current_answer(self):
        selected = self._get_selected_options()
        custom = self._get_custom_input_text()
        # 草稿：无论激活与否都保留（切选项/翻页不丢字），但只有激活态才计入提交
        draft = self._custom_input_widget.get_text() if self._custom_input_widget else ""
        parts = []
        if selected:
            parts.extend(f"【{s['label']}】" for s in selected)
        if custom:
            parts.append(custom)
        if parts or draft:
            self._answers[self._current_index] = {
                "text": "；".join(parts),
                "custom": bool(custom),
                "custom_text": draft,  # 全量草稿，用于翻页恢复
            }
        else:
            self._answers.pop(self._current_index, None)

    def _restore_answer(self, answer):
        if answer is None:
            for w in self._option_widgets:
                if w.isVisible():
                    if hasattr(w, "set_selected"):
                        w.set_selected(False)
                    elif hasattr(w, "set_checked"):
                        w.set_checked(False)
            if self._custom_input_widget:
                self._custom_input_widget.set_active(False)
            return

        text = answer["text"] if isinstance(answer, dict) else answer
        custom_used = answer.get("custom", False) if isinstance(answer, dict) else ("输入自己的答案" in text)

        for w in self._option_widgets:
            if w.isVisible():
                if hasattr(w, "set_selected"):
                    w.set_selected(text and w._label_text in text)
                elif hasattr(w, "set_checked"):
                    w.set_checked(text and w._label_text in text)
        if self._custom_input_widget:
            self._custom_input_widget.set_active(custom_used)
            if isinstance(answer, dict):
                custom_text = answer.get("custom_text", "") or answer.get("text", "")
                # 如果是混合答案（选项+自定义），提取纯自定义部分
                import re

                pure = re.sub(r"【[^】]+】[；]?", "", custom_text).strip("；").strip()
                if pure:
                    self._custom_input_widget.set_content(pure)

    def _on_back(self):
        self._save_current_answer()
        if self._current_index > 0:
            self._current_index -= 1
            self.setUpdatesEnabled(False)
            self._render_current()
            self.setUpdatesEnabled(True)
            # 内容变更后强制几何重新计算，确保容器高度同步更新
            self.updateGeometry()
            self._emit_height_changed()

    def _on_next(self):
        self._save_current_answer()
        total = len(self._questions)
        if self._current_index < total - 1:
            self._current_index += 1
            self.setUpdatesEnabled(False)
            self._render_current()
            self.setUpdatesEnabled(True)
            # 内容变更后强制几何重新计算，确保容器高度同步更新
            self.updateGeometry()
            self._emit_height_changed()
        else:
            self._build_and_emit_answer()

    def _on_ignore(self):
        self.cancelled.emit()

    def _build_and_emit_answer(self):
        parts = []
        for i, q in enumerate(self._questions):
            q_text = q.get("question", f"问题{i + 1}")
            data = self._answers.get(i)
            if data:
                answer_text = data["text"] if isinstance(data, dict) else data
                parts.append(f"问题「{q_text}」的回答：\n{answer_text}")
        if not parts:
            self.cancelled.emit()
            return
        self.answered.emit("\n---\n".join(parts))

    def set_opacity(self, opacity: float):
        """淡出通道：底色按 opacity 降 alpha，其余表面参数与 _apply_card_style 同源"""
        Colors.refresh()
        alpha = max(1, int(opacity * 255))
        self.setStyleSheet(CardStyles.floating("QuestionFloatingWidget", alpha=alpha))

    # ══════════════════ 超时倒计时（question.control 能力驱动） ══════════════════

    def start_countdown(self, total_sec: int) -> None:
        """启动右上角倒计时徽标（total_sec <= 0 时 no-op）"""
        if total_sec <= 0:
            return
        self._countdown_left = int(total_sec)
        if self._countdown_timer is None:
            self._countdown_timer = QTimer(self)
            self._countdown_timer.setInterval(1000)
            self._countdown_timer.timeout.connect(self._tick_countdown)
        self._countdown_chip.start(self._countdown_left)
        self._countdown_timer.start()

    def stop_countdown(self) -> None:
        """停表并隐藏倒计时徽标（答完/取消/清理路径统一调用）"""
        if self._countdown_timer is not None:
            self._countdown_timer.stop()
        self._countdown_left = None
        self._countdown_chip.stop()

    def _tick_countdown(self) -> None:
        if self._countdown_left is None:
            return
        self._countdown_left -= 1
        if self._countdown_left <= 0:
            # 终局由宿主/插件的超时定时器落动作，此处只负责收起显示
            self.stop_countdown()
            return
        self._countdown_chip.set_left(self._countdown_left)

    def snapshot(self) -> dict:
        """当前提问卡状态快照（超时插件拼回传文本用）

        answers 保留每题已答文本（index → 纯文本，不含内部 dict 结构）。
        """
        self._save_current_answer()  # 正在编辑的当前题也计入
        answers = {}
        for index, data in self._answers.items():
            text = data.get("text") if isinstance(data, dict) else data
            if text:
                answers[index] = str(text)
        return {
            "questions": list(self._questions),
            "index": self._current_index,
            "total": len(self._questions),
            "answers": answers,
        }

    def submit_answer_text(self, text: str) -> None:
        """代用户提交答案（与用户点「提交」同一条出口）"""
        if not text:
            self._on_ignore()
            return
        self.answered.emit(text)
