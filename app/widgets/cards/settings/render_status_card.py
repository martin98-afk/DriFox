# -*- coding: utf-8 -*-
"""显示默认网页内核及本进程的 Qt 图形配置。"""

from __future__ import annotations

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication
from qfluentwidgets import (
    ConfigItem,
    InfoBar,
    InfoBarPosition,
    SettingCard,
    TransparentToolButton,
)
from app.utils.app_icon import AppIcon

from app.utils.design_tokens import Colors, font_size_css
from app.utils.render_env import describe_applied
from app.utils.utils import get_font_family_css

# 环境变量 → 后端档位显示文本（刻意简短：这行会进卡片 sizeHint，太长会把设置
# 弹窗整体顶宽；完整参数只在 tooltip / 复制里给）
_BACKEND_TEXT = {
    "hardware": "硬件 D3D11",
    "software": "软件 WARP",
    "software_gl": "软件 GL",
    "vulkan": "Vulkan",
    "d3d9": "D3D9",
    "custom": "外部覆盖",
    "": "系统默认",
}


class RenderStatusCard(SettingCard):
    """当前生效参数回显 + 复制 / 恢复默认"""

    def __init__(self, render_items, parent=None):
        """
        Args:
            render_items: Render 组 ConfigItem 列表（「恢复默认」的作用对象）
            parent: 父控件
        """
        super().__init__(AppIcon.INFO, "网页与桌面渲染", "", parent)
        self._items: list[ConfigItem] = list(render_items)
        self._applied: dict = {}

        self.copyBtn = TransparentToolButton(AppIcon.COPY, self)
        self.copyBtn.setToolTip("复制完整参数")
        self.copyBtn.setFocusPolicy(Qt.NoFocus)
        self.copyBtn.clicked.connect(self._on_copy)

        self.resetBtn = TransparentToolButton(AppIcon.SYNC, self)
        self.resetBtn.setToolTip("恢复默认（需重启生效）")
        self.resetBtn.setFocusPolicy(Qt.NoFocus)
        self.resetBtn.clicked.connect(self._on_reset)

        self.hBoxLayout.addWidget(self.copyBtn, 0, Qt.AlignRight)
        self.hBoxLayout.addSpacing(4)
        self.hBoxLayout.addWidget(self.resetBtn, 0, Qt.AlignRight)

        self.refresh_status()

    # ------------------------------------------------------------------
    # 回显
    # ------------------------------------------------------------------
    def refresh_status(self) -> None:
        """重新读取环境变量并刷新文案（切页/主题刷新时调用）"""
        self._applied = describe_applied()
        s = self._applied
        backend = _BACKEND_TEXT.get(s["backend"], s["backend"] or "系统默认")
        self.setContent(f"默认网页内核 Servo · Qt 桌面图形 {backend}")
        self.contentLabel.setToolTip(self.detail_text())
        self._apply_content_style()

    def detail_text(self) -> str:
        """完整参数文本（tooltip / 复制共用）"""
        s = self._applied or describe_applied()
        lines = ["默认网页内核：Servo"]
        if s.get("servo_graphics"):
            lines.append(f"DRIFOX_SERVO_GRAPHICS={s['servo_graphics']}")
        if s["opengl"]:
            lines.append(f"QT_OPENGL={s['opengl']}")
        if s["angle"]:
            lines.append(f"QT_ANGLE_PLATFORM={s['angle']}")
        lines.append(f"Qt.AA_UseOpenGLES={'开' if QApplication.testAttribute(Qt.AA_UseOpenGLES) else '关'}")
        lines.append(
            f"Qt.AA_ShareOpenGLContexts={'开' if QApplication.testAttribute(Qt.AA_ShareOpenGLContexts) else '关'}"
        )
        return "\n".join(lines)

    def _apply_content_style(self) -> None:
        """必须显式写 font-size：会盖掉 apply_font_size_to_widget 的 content 规则"""
        self.contentLabel.setStyleSheet(
            f"QLabel#contentLabel {{ color: {Colors.TEXT_SECONDARY}; background: transparent; "
            f"{get_font_family_css()} {font_size_css(11)} }}"
        )

    def refresh_style(self) -> None:
        """主题/字体刷新链：重刷文案配色与回显内容"""
        self.refresh_status()

    # ------------------------------------------------------------------
    # 操作
    # ------------------------------------------------------------------
    def _on_copy(self) -> None:
        QApplication.clipboard().setText(self.detail_text())
        self._toast("已复制", "渲染参数已复制到剪贴板")

    def _on_reset(self) -> None:
        from app.utils.config import Settings

        cfg = Settings.get_instance()
        for item in self._items:
            cfg.set(item, item.defaultValue, save=True)
        self._toast("已恢复默认", "重启后生效")

    def _toast(self, title: str, content: str) -> None:
        """轻提示（parent 取顶层窗口，避免被设置卡裁切）"""
        parent = self.window()
        InfoBar.success(
            title=title,
            content=content,
            position=InfoBarPosition.BOTTOM,
            duration=2500,
            parent=parent if parent is not None else self,
        )
