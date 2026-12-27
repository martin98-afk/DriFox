# -*- coding: utf-8 -*-
"""UI 组件 — 缓存行 + 风格化弹窗

设计约束（闭包）：
- 不导入 plugins.conversation_engine.core 或 plugins.qt_frontend.widgets 内部的任何模块
"""

from typing import Optional

from PyQt5.QtCore import QSize, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from drifox_zero.sdk import BodyLabel, MaskDialogBase, TransparentPushButton, isDarkTheme

from .icons import svg_pixmap
from .scanner import _format_size


def _on_accent_text(accent: str) -> str:
    """accent 实心底上的前景文字色。

    真黑（true-black）/ amoled-black / slinky-grey 等主题把 accent 定为纯白，
    按钮再写死 ``color: #ffffff`` 就是白底白字，文字完全看不见。
    这里按底色相对亮度选：亮底用深字，暗底用白字。
    """
    c = QColor(accent)
    if not c.isValid():
        return "#ffffff"

    def _lin(v: int) -> float:
        v /= 255.0
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    lum = 0.2126 * _lin(c.red()) + 0.7152 * _lin(c.green()) + 0.0722 * _lin(c.blue())
    return "#1A1F2B" if lum > 0.35 else "#ffffff"


# ── 单个缓存行 ──────────────────────────────────────────

class _ElidedLabel(QLabel):
    """超宽时右侧出省略号的单行标签。

    QLabel 压缩到小于文本宽度会直接硬裁（半个字），窄容器（左侧停靠区可拖到
    240px 左右）里很难看。这里自绘 elidedText，颜色仍取 QSS 写入的 palette，
    字号/字族沿用自己的 font。完整文本挂 tooltip。
    """

    def __init__(self, text: str = "", parent: Optional[QWidget] = None, min_chars: int = 0):
        super().__init__(text, parent)
        self._full_text = text
        self._min_chars = min_chars
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)

    def setText(self, text: str):
        self._full_text = text
        super().setText(text)
        self.setToolTip(text)

    def minimumSizeHint(self) -> QSize:
        fm = self.fontMetrics()
        # 完整文本本身就窄时按实际宽度，宽文本最多压到 min_chars 个字符 + 省略号
        full = fm.horizontalAdvance(self._full_text)
        floor = fm.horizontalAdvance("中" * self._min_chars + "…") if self._min_chars else fm.horizontalAdvance("…")
        return QSize(min(full, floor), super().minimumSizeHint().height())

    def paintEvent(self, event):
        p = QPainter(self)
        p.setPen(self.palette().color(self.foregroundRole()))
        text = self.fontMetrics().elidedText(self._full_text, Qt.ElideRight, max(0, self.width() - 2))
        p.drawText(self.rect(), Qt.AlignLeft | Qt.AlignVCenter, text)



class _CacheItemRow(QWidget):
    """单个缓存项行：勾选框 + 图标 + 名称 + 大小"""

    toggled = pyqtSignal()

    def __init__(self, cache_id: str, icon: str, label: str, parent=None, tip: str = "", default_checked: bool = True):
        super().__init__(parent)
        self._cache_id = cache_id
        self._icon = icon
        self._label = label
        self._tip = tip
        self._size_bytes = 0
        self._checked = default_checked
        self._font_family = ""
        self._font_size = 0
        self._accent_color = "#62a0ea"
        self._is_dark = isDarkTheme()
        self._setup_ui()
        self.setFixedHeight(44)

    def set_font_ctx(self, font_family: str, font_size: int):
        self._font_family = font_family
        self._font_size = font_size
        self._update_styles()

    def set_accent_color(self, color: str):
        self._accent_color = color
        self._update_checkbox_style()

    def set_dark_mode(self, is_dark: bool):
        self._is_dark = is_dark
        self._update_styles()

    def _setup_ui(self):
        # WA_StyledBackground：让 QSS background 在普通 QWidget 上生效（hover 高亮需要）
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setObjectName("cacheRow")
        self._apply_row_bg()
        if self._tip:
            self.setToolTip(self._tip)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 14, 8)
        layout.setSpacing(10)

        self._checkbox = QCheckBox(self)
        self._checkbox.setAccessibleName(self._label)
        self._checkbox.setAccessibleDescription(self._tip)
        self._checkbox.setChecked(self._checked)
        self._checkbox.setEnabled(False)
        self._checkbox.setFixedSize(20, 20)
        self._checkbox.stateChanged.connect(self._on_toggled)
        self._update_checkbox_style()
        layout.addWidget(self._checkbox)

        # 图标底座：圆角色块，勾选时随 accent 同步点亮，现代感关键细节
        self._icon_chip = QWidget(self)
        self._icon_chip.setFixedSize(28, 28)
        self._icon_chip.setStyleSheet("background: rgba(128,128,128,0.10); border-radius: 8px;")
        chip_lay = QHBoxLayout(self._icon_chip)
        chip_lay.setContentsMargins(0, 0, 0, 0)
        self._icon_label = QLabel(self._icon_chip)
        self._icon_label.setFixedSize(20, 20)
        self._icon_label.setAlignment(Qt.AlignCenter)
        self._icon_label.setStyleSheet("background: transparent;")
        chip_lay.addWidget(self._icon_label)
        self._render_icon()
        layout.addWidget(self._icon_chip)

        _tc_init = "rgba(255,255,255,0.88)" if self._is_dark else "rgba(0,0,0,0.88)"
        self._name_label = _ElidedLabel(self._label, self, min_chars=0)
        self._name_label.setStyleSheet(f"color: {_tc_init}; background: transparent; font-size: 13px;")
        # 名称列吸收多余宽度；窄宽度下允许压到省略号（右侧大小始终保留）
        self._name_label.setToolTip(f"{self._label}\n{self._tip}" if self._tip else self._label)
        layout.addWidget(self._name_label, 1)

        _tcs_init = "rgba(255,255,255,0.45)" if self._is_dark else "rgba(0,0,0,0.45)"
        self._size_label = QLabel("扫描中…", self)
        self._size_label.setStyleSheet(
            f"color: {_tcs_init}; background: transparent; font-size: 13px; font-weight: 500;"
        )
        layout.addWidget(self._size_label)

        self.setCursor(Qt.PointingHandCursor)

    def _apply_row_bg(self):
        """行卡片化：勾选且有内容时 accent 淡底描边，否则透明 + hover 微亮。
        所有状态都保留 1px border 占位，避免切换时布局跳动。
        注意：_setup_ui 开头会先调一次，此时 _checkbox 可能尚未创建，须防御读取。"""
        checkbox = getattr(self, "_checkbox", None)
        checked = checkbox is not None and checkbox.isChecked()
        active = checked and self._size_bytes > 0
        idle_hover = "rgba(255,255,255,0.05)" if self._is_dark else "rgba(0,0,0,0.04)"
        accent = QColor(self._accent_color)
        if active and accent.isValid():
            bg = f"rgba({accent.red()},{accent.green()},{accent.blue()},24)"
            border = f"rgba({accent.red()},{accent.green()},{accent.blue()},70)"
            hover_bg = bg
            hover_border = f"rgba({accent.red()},{accent.green()},{accent.blue()},110)"
        else:
            bg, border = "transparent", "transparent"
            hover_bg, hover_border = idle_hover, "transparent"
        self.setStyleSheet(
            f"QWidget#cacheRow {{ background: {bg}; border: 1px solid {border}; border-radius: 9px; }}"
            f"QWidget#cacheRow:hover {{ background: {hover_bg}; border: 1px solid {hover_border}; }}"
        )

    def _render_icon(self):
        """SVG 线性图标：勾选时 accent 高亮 + 底座同步点亮；未勾选降透明灰"""
        if not hasattr(self, "_icon_label"):
            return
        checked = self._checkbox.isChecked()
        if checked:
            color = self._accent_color
            chip_bg = "rgba(128,128,128,0.10)"
            c = QColor(self._accent_color)
            if c.isValid():
                chip_bg = f"rgba({c.red()},{c.green()},{c.blue()},30)"
        else:
            # QtSvg 不支持用 QSS 的 rgba() 表示描边，未选中时也要看得清图标。
            color = "#b2b9c5" if self._is_dark else "#626d7e"
            chip_bg = "rgba(128,128,128,0.10)"
        self._icon_label.setPixmap(svg_pixmap(self._icon, color, size=16, dpr=self.devicePixelRatioF()))
        if hasattr(self, "_icon_chip"):
            self._icon_chip.setStyleSheet(f"background: {chip_bg}; border-radius: 8px;")

    def _update_styles(self):
        ff = self._font_family
        fs = self._font_size
        checked = self._checkbox.isChecked()
        opacity = 1.0 if self._checkbox.isEnabled() else 0.45

        if not hasattr(self, "_is_dark"):
            self._is_dark = isDarkTheme()

        if self._is_dark:
            tc = f"rgba(255,255,255,{0.9 * opacity})"
            tcs = f"rgba(255,255,255,{0.45 * opacity})"
        else:
            tc = f"rgba(0,0,0,{0.9 * opacity})"
            tcs = f"rgba(0,0,0,{0.45 * opacity})"

        font_qss = f"font-family: '{ff}';" if ff else ""
        self._render_icon()
        self._apply_row_bg()
        # 勾选且有内容：大小数字用 accent 加重，形成「待清理」视觉焦点
        active = self._checkbox.isChecked() and self._size_bytes > 0
        size_color = self._accent_color if active else tcs
        self._name_label.setStyleSheet(
            f"color: {tc}; background: transparent; font-size: {max(13, fs - 1)}px; font-weight: 500; {font_qss}"
        )
        self._size_label.setStyleSheet(
            f"color: {size_color}; background: transparent; font-size: {max(13, fs - 1)}px; "
            f"font-weight: 600; {font_qss}"
        )

    def _update_checkbox_style(self):
        c = self._accent_color
        icon_set = "icons" if _on_accent_text(c) == "#ffffff" else "icons_light"
        self._checkbox.setStyleSheet(f"""
            QCheckBox::indicator {{
                width: 17px;
                height: 17px;
                border-radius: 5px;
                border: 1.5px solid rgba(128,128,128,0.35);
                background: transparent;
            }}
            QCheckBox::indicator:checked {{
                background-color: {c};
                image: url(:/{icon_set}/check.svg);
                border: 1px solid {c};
            }}
            QCheckBox::indicator:hover {{
                border: 1.5px solid {c};
            }}
            QCheckBox::indicator:disabled {{
                border: 1.5px solid rgba(128,128,128,0.18);
            }}
        """)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # 侧栏缩窄时先让装饰图标让位，保留名称、复选框和大小。
        self._icon_chip.setVisible(event.size().width() >= 264)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self._checkbox.isEnabled():
            self._checkbox.click()
            event.accept()
            return
        super().mousePressEvent(event)

    def _on_toggled(self):
        self._update_styles()
        self.toggled.emit()

    def cache_id(self) -> str:
        return self._cache_id

    def is_checked(self) -> bool:
        return self._checkbox.isChecked()

    def set_checked(self, checked: bool):
        self._checkbox.setChecked(checked)

    def set_size(self, size_bytes: int):
        self._size_bytes = size_bytes
        self.setCursor(Qt.PointingHandCursor if size_bytes > 0 else Qt.ArrowCursor)
        if size_bytes < 0:
            self._checkbox.setChecked(False)
            self._size_label.setText("N/A")
            self._checkbox.setEnabled(False)
        elif size_bytes == 0:
            self._size_label.setText("0 B")
            self._checkbox.setChecked(False)
            self._checkbox.setEnabled(False)
        else:
            self._size_label.setText(_format_size(size_bytes))
            self._checkbox.setEnabled(True)
        self._update_styles()

    def can_clean(self) -> bool:
        return self._size_bytes > 0

    def get_size(self) -> int:
        return self._size_bytes if self.is_checked() else 0

    def get_contribution(self) -> int:
        return self._size_bytes if (self.is_checked() and self._size_bytes > 0) else 0


# ── 统一 MaskDialogBase 风格弹窗 ──────────────────────


class _StyledCleanerDialog(MaskDialogBase):
    """统一 MaskDialogBase 风格的确认弹窗"""

    def __init__(
        self,
        parent,
        title: str,
        text: str,
        *,
        tc: str,
        ff: str,
        fs: int,
        accent_bg: str,
        card_bg: str,
        border_c: str,
        hover_bg: str,
        yes_text: str = "是",
        no_text: str = "否",
        default_yes: bool = False,
    ):
        super().__init__(parent)
        self._result = False
        self._init_ui(title, text, tc, ff, fs, accent_bg, card_bg, border_c, hover_bg, yes_text, no_text, default_yes)

    def _init_ui(self, title, text, tc, ff, fs, accent_bg, card_bg, border_c, hover_bg, yes_text, no_text, default_yes):
        self.setShadowEffect(60, (0, 10), QColor(0, 0, 0, 100))
        self.setClosableOnMaskClicked(True)
        self.setDraggable(True)
        self.setMaskColor(QColor(0, 0, 0, 76))

        self.widget.setObjectName("cleanerStyledDialog")
        self.widget.setStyleSheet(f"""
            #cleanerStyledDialog {{
                background-color: {card_bg};
                border: 1px solid {border_c};
                border-radius: 8px;
            }}
        """)

        layout = QVBoxLayout(self.widget)
        layout.setContentsMargins(28, 28, 28, 20)
        layout.setSpacing(0)

        title_lb = BodyLabel(title, self.widget)
        title_lb.setWordWrap(True)
        title_lb.setStyleSheet(
            f"color: {tc}; background: transparent; "
            f"{f'font-family: "{ff}";' if ff else ''}"
            f"font-size: {max(8, fs + 2)}px; font-weight: bold;"
        )
        layout.addWidget(title_lb)

        layout.addSpacing(12)

        content_lb = BodyLabel(text, self.widget)
        content_lb.setWordWrap(True)
        content_lb.setStyleSheet(
            f"color: {tc}; background: transparent; "
            f"{f'font-family: "{ff}";' if ff else ''}"
            f"font-size: {max(8, fs - 1)}px; line-height: 1.6;"
        )
        layout.addWidget(content_lb)
        layout.addSpacing(20)
        layout.addStretch()

        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(10)

        cancel_btn = TransparentPushButton(no_text, self.widget)
        cancel_btn.setCursor(Qt.PointingHandCursor)
        cancel_btn.setFixedHeight(36)
        cancel_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {card_bg};
                color: {tc};
                border: 1px solid {border_c};
                border-radius: 8px;
                padding: 4px 28px;
                {f'font-family: "{ff}";' if ff else ""}
                font-size: {max(8, fs - 1)}px;
            }}
            QPushButton:hover {{
                background-color: {hover_bg};
                border-color: {accent_bg};
            }}
        """)
        cancel_btn.clicked.connect(self._on_cancel)

        confirm_btn = TransparentPushButton(yes_text, self.widget)
        confirm_btn.setCursor(Qt.PointingHandCursor)
        confirm_btn.setFixedHeight(36)
        confirm_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {accent_bg};
                color: {_on_accent_text(accent_bg)};
                border: none;
                border-radius: 8px;
                padding: 4px 28px;
                {f'font-family: "{ff}";' if ff else ""}
                font-size: {max(8, fs - 1)}px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background-color: {accent_bg};
            }}
        """)
        confirm_btn.clicked.connect(self._on_confirm)

        if default_yes:
            confirm_btn.setDefault(True)
            confirm_btn.setFocus()
        else:
            cancel_btn.setDefault(True)
            cancel_btn.setFocus()

        btn_layout.addStretch()
        btn_layout.addWidget(cancel_btn)
        btn_layout.addWidget(confirm_btn)
        layout.addLayout(btn_layout)

        # 布局管理 + 居中：MaskDialogBase 默认 addWidget 无对齐参数导致
        # widget 高度 = layout 高度（dialog 全屏）；显式 AlignCenter 让 widget
        # 按内容自适应并居中于 dialog（勿 removeWidget——脱离布局后位置固定 (0,0)，
        # 弹窗会钉在主窗口左上角）
        self._hBoxLayout.addWidget(self.widget, 0, Qt.AlignCenter)
        # 内容自适应：minSize 保底（420×220）、maxSize 防撑爆（620×720）
        self.widget.setMinimumSize(420, 220)
        self.widget.setMaximumSize(620, 720)

    def _on_confirm(self):
        self._result = True
        self.close()

    def _on_cancel(self):
        self._result = False
        self.close()


class _StyledCleanerInfoDialog(MaskDialogBase):
    """统一 MaskDialogBase 风格的信息提示弹窗 — 单按钮「知道了」"""

    def __init__(self, parent, title: str, text: str, *, tc, ff, fs, accent_bg, card_bg, border_c):
        super().__init__(parent)
        self._init_ui(title, text, tc, ff, fs, accent_bg, card_bg, border_c)

    def _init_ui(self, title, text, tc, ff, fs, accent_bg, card_bg, border_c):
        self.setShadowEffect(60, (0, 10), QColor(0, 0, 0, 100))
        self.setClosableOnMaskClicked(True)
        self.setDraggable(True)
        self.setMaskColor(QColor(0, 0, 0, 76))

        self.widget.setObjectName("cleanerStyledInfo")
        self.widget.setStyleSheet(f"""
            #cleanerStyledInfo {{
                background-color: {card_bg};
                border: 1px solid {border_c};
                border-radius: 8px;
            }}
        """)

        layout = QVBoxLayout(self.widget)
        layout.setContentsMargins(28, 28, 28, 20)
        layout.setSpacing(0)

        title_lb = BodyLabel(title, self.widget)
        title_lb.setWordWrap(True)
        title_lb.setStyleSheet(
            f"color: {tc}; background: transparent; "
            f"{f'font-family: "{ff}";' if ff else ''}"
            f"font-size: {max(8, fs + 2)}px; font-weight: bold;"
        )
        layout.addWidget(title_lb)

        layout.addSpacing(12)

        content_lb = BodyLabel(text, self.widget)
        content_lb.setWordWrap(True)
        content_lb.setStyleSheet(
            f"color: {tc}; background: transparent; "
            f"{f'font-family: "{ff}";' if ff else ''}"
            f"font-size: {max(8, fs - 1)}px; line-height: 1.6;"
        )
        layout.addWidget(content_lb)

        layout.addStretch()

        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(10)

        ok_btn = TransparentPushButton("知道了", self.widget)
        ok_btn.setCursor(Qt.PointingHandCursor)
        ok_btn.setFixedHeight(36)
        ok_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {accent_bg};
                color: {_on_accent_text(accent_bg)};
                border: none;
                border-radius: 8px;
                padding: 4px 28px;
                {f'font-family: "{ff}";' if ff else ""}
                font-size: {max(8, fs - 1)}px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background-color: {accent_bg};
            }}
        """)
        ok_btn.setDefault(True)
        ok_btn.setFocus()
        ok_btn.clicked.connect(self.close)

        btn_layout.addStretch()
        btn_layout.addWidget(ok_btn)
        layout.addLayout(btn_layout)

        # 布局管理 + 居中：显式 AlignCenter 避免默认无对齐导致的
        # widget 高度 = layout 高度（dialog 全屏）；勿 removeWidget——
        # 脱离布局后位置固定 (0,0)，弹窗会钉在主窗口左上角
        self._hBoxLayout.addWidget(self.widget, 0, Qt.AlignCenter)
        # 内容自适应：minSize 保底（400×180），maxSize 防撑爆（600×720）
        self.widget.setMinimumSize(400, 180)
        self.widget.setMaximumSize(600, 720)


# ── 弹窗工厂函数 ──────────────────────────────────────


def _styled_cleaner_confirm(
    parent: QWidget,
    title: str,
    text: str,
    *,
    color_source: Optional[QWidget] = None,
    yes_text: str = "是",
    no_text: str = "否",
    default_yes: bool = False,
) -> bool:
    """系统清理插件确认弹窗 — 从父链查找卡片缓存的颜色"""
    tc = "rgba(255,255,255,0.9)" if isDarkTheme() else "rgba(0,0,0,0.88)"
    ff = ""
    fs = 14
    theme_colors: dict = {}

    p = color_source or parent
    while p is not None:
        cached = getattr(p, "_cached_tc", None)
        if cached is not None:
            tc = cached
            ff = getattr(p, "_cached_font_family", "")
            fs = getattr(p, "_cached_font_size", 14)
            theme_colors = getattr(p, "_cached_theme_colors", {})
            break
        p = p.parent()

    accent_bg = theme_colors.get("danger") or "#bd3434"
    card_bg = theme_colors.get("content_bg", "#2a2a2e" if isDarkTheme() else "#ffffff")
    border_c = theme_colors.get("border", "rgba(128,128,128,0.15)")
    hover_bg = theme_colors.get("hover_bg", "rgba(255,255,255,0.08)" if isDarkTheme() else "rgba(0,0,0,0.06)")

    dialog = _StyledCleanerDialog(
        parent,
        title,
        text,
        tc=tc,
        ff=ff,
        fs=fs,
        accent_bg=accent_bg,
        card_bg=card_bg,
        border_c=border_c,
        hover_bg=hover_bg,
        yes_text=yes_text,
        no_text=no_text,
        default_yes=default_yes,
    )
    dialog.exec_()
    return dialog._result


def _styled_cleaner_info(parent: QWidget, title: str, text: str, *, color_source: Optional[QWidget] = None):
    """系统清理插件信息弹窗 — 从父链查找卡片缓存的颜色"""
    tc = "rgba(255,255,255,0.9)" if isDarkTheme() else "rgba(0,0,0,0.88)"
    ff = ""
    fs = 14
    theme_colors: dict = {}

    p = color_source or parent
    while p is not None:
        cached = getattr(p, "_cached_tc", None)
        if cached is not None:
            tc = cached
            ff = getattr(p, "_cached_font_family", "")
            fs = getattr(p, "_cached_font_size", 14)
            theme_colors = getattr(p, "_cached_theme_colors", {})
            break
        p = p.parent()

    accent_bg = theme_colors.get("accent", "") or ("#62a0ea" if isDarkTheme() else "#2878dc")
    card_bg = theme_colors.get("content_bg", "#2a2a2e" if isDarkTheme() else "#ffffff")
    border_c = theme_colors.get("border", "rgba(128,128,128,0.15)")

    dialog = _StyledCleanerInfoDialog(
        parent,
        title,
        text,
        tc=tc,
        ff=ff,
        fs=fs,
        accent_bg=accent_bg,
        card_bg=card_bg,
        border_c=border_c,
    )
    dialog.exec_()
