# -*- coding: utf-8 -*-
"""默认项目目录设置卡（设置 → 通用 → 项目与工作区）

语义：
- 配置项 ``General.DefaultWorkspacesDir`` 为空 = 内置默认（``~/.drifox/workspaces``；
  指定 ``DRIFOX_DATA_DIR`` 时随实例隔离，见 ``app.utils.app_paths``）；
- 只影响之后自动创建的项目目录，不迁移已有项目已持久化的工作目录；
- 配置路径不可用（拔掉的移动盘/他机同步路径）时运行时回退内置默认，卡片如实提示。
"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog
from loguru import logger
from qfluentwidgets import InfoBar, InfoBarPosition, PushButton, SettingCard

from app.utils.app_icon import AppIcon
from app.utils.app_paths import get_default_workspaces_dir
from app.utils.design_tokens import Colors, font_size_css
from app.utils.utils import get_font_family_css
from app.widgets.elided_label import _ElidedLabel


class WorkspacesDirCard(SettingCard):
    """默认项目目录根：显示生效路径，可更改或恢复内置默认"""

    def __init__(self, cfg, parent=None):
        super().__init__(AppIcon.FOLDER, "默认项目目录", None, parent)
        self.cfg = cfg
        self.setFixedHeight(70)

        # 路径行：中间省略 + tooltip 全文，长路径不撑破卡片
        self.pathLabel = _ElidedLabel("", self)
        self.pathLabel.setMinimumWidth(60)
        self.vBoxLayout.addWidget(self.pathLabel)
        # 不设伸缩因子时设置卡末尾的 addStretch(1) 会吃掉全部余宽，
        # 路径列只剩 sizeHint（实测 84px，整条路径全被省略成 C:…用）
        self.hBoxLayout.setStretchFactor(self.vBoxLayout, 8)

        self.changeBtn = PushButton("更改", self)
        self.resetBtn = PushButton("恢复默认", self)
        for btn in (self.changeBtn, self.resetBtn):
            btn.setFixedHeight(28)
            btn.setCursor(Qt.PointingHandCursor)
            self.hBoxLayout.addSpacing(8)
            self.hBoxLayout.addWidget(btn, 0, Qt.AlignVCenter)
        self.changeBtn.clicked.connect(self._on_change)
        self.resetBtn.clicked.connect(self._on_reset)
        # 云同步/外部改写配置时同步回显（绑方法而非 lambda：控件销毁后自动断连）
        try:
            self.cfg.default_workspaces_dir.valueChanged.connect(self._on_config_value_changed)
        except Exception:
            pass

        self.refresh_style()
        self._refresh_text()

    # ── 状态 ──────────────────────────────────────────────

    def _override(self) -> str:
        return str(self.cfg.default_workspaces_dir.value or "").strip()

    def _effective_root(self) -> Path:
        return get_default_workspaces_dir(self._override())

    def _on_config_value_changed(self, _value=None) -> None:
        """配置外部变更（云同步/恢复默认）→ 重算回显"""
        try:
            self._refresh_text()
        except RuntimeError:
            pass  # 控件已销毁

    def _refresh_text(self) -> None:
        override = self._override()
        effective = self._effective_root()
        if not override:
            text = f"默认：{effective}"
            self.resetBtn.setVisible(False)
        else:
            configured = Path(os.path.expanduser(override))
            applied = os.path.normcase(str(configured.absolute())) == os.path.normcase(str(effective))
            text = str(effective) if applied else f"{effective}（设置的 {override} 不可用）"
            self.resetBtn.setVisible(True)
        self.pathLabel.setText(text)
        self.setToolTip(
            "未绑定根目录的项目会在此目录下自动建项目文件夹。\n"
            "只影响之后新建的项目目录；已有项目保持各自的工作目录。"
        )

    def refresh_style(self) -> None:
        """主题/字号刷新：设置卡本体由 qfw 处理，自绘路径行手写 QSS"""
        self.pathLabel.setStyleSheet(
            f"color: {Colors.TEXT_SECONDARY}; background: transparent; "
            f"{font_size_css(11)} {get_font_family_css()}"
        )

    # ── 交互 ──────────────────────────────────────────────

    def _on_change(self) -> None:
        start = str(self._effective_root())
        if not os.path.isdir(start):
            start = str(Path.home())
        folder = QFileDialog.getExistingDirectory(
            self.window(),
            "选择默认项目目录",
            start,
            QFileDialog.ShowDirsOnly | QFileDialog.DontResolveSymlinks,
        )
        if not folder:
            return
        try:
            self.cfg.default_workspaces_dir.value = folder
            self.cfg.save()
        except Exception as e:  # noqa: BLE001 - 配置写失败不崩设置页
            logger.warning(f"[WorkspacesDirCard] 保存默认项目目录失败: {e}")
            InfoBar.error(
                title="保存失败",
                content=f"无法保存默认项目目录: {e}",
                orient=Qt.Horizontal,
                isClosable=True,
                position=InfoBarPosition.BOTTOM,
                duration=4000,
                parent=self.window() or self,
            )
            return
        self._refresh_text()
        InfoBar.success(
            title="已更新默认项目目录",
            content="之后自动创建的项目文件夹将放在此目录下",
            orient=Qt.Horizontal,
            isClosable=True,
            position=InfoBarPosition.BOTTOM,
            duration=3000,
            parent=self.window() or self,
        )

    def _on_reset(self) -> None:
        try:
            self.cfg.default_workspaces_dir.value = ""
            self.cfg.save()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[WorkspacesDirCard] 恢复默认目录失败: {e}")
            return
        self._refresh_text()
