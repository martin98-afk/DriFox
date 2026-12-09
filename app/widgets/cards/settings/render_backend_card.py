# -*- coding: utf-8 -*-
"""渲染后端下拉卡：说明随所选档位变化。

基类的 OptionsSettingCard 只有一个共用 content，7 个档位挤在一行里说不清差别。
这里继承后把头部说明做成**跟着当前值走**的一行短描述，展开后的每个单选项再挂
一个 tooltip 写清「它是什么 / 什么时候用」。

描述刻意短（≤ 18 字）：它在 header 的 contentLabel 里，而 contentLabel 的
sizeHint 会沿布局链把设置弹窗顶宽（见 render_status_card 的同类坑）。
"""

from __future__ import annotations

from qfluentwidgets import OptionsSettingCard, qconfig
from app.utils.app_icon import AppIcon

DESCRIPTIONS = {
    "auto": "Qt 使用 WARP，网页优先使用显卡",
    "hardware": "桌面界面使用 D3D11 显卡驱动",
    "software": "桌面和 Servo 网页均使用 WARP",
    "software_gl": "桌面界面使用软件 OpenGL",
    "vulkan": "请求 ANGLE 使用 Vulkan 后端",
    "d3d9": "请求 ANGLE 使用 D3D9 后端",
}


class RenderBackendCard(OptionsSettingCard):
    """渲染后端选择卡：头部说明随档位变化 + 每档 tooltip 详解"""

    def __init__(self, configItem, texts, parent=None):
        super().__init__(configItem, AppIcon.SPEED_HIGH, "Windows 图形后端", content="", texts=texts, parent=parent)
        # 展开后的单选项挂 tooltip（基类只塞了 RadioButton，没有说明）
        for button in self.buttonGroup.buttons():
            button.setToolTip(DESCRIPTIONS.get(button.property(self.configName), ""))
        # setValue 会刷新头部说明；基类构造时已调过一次，这里再补一次确保文案就位
        self.setValue(qconfig.get(configItem))

    def setValue(self, value):
        """选中档位 → 同步单选项 + 头部说明"""
        super().setValue(value)
        self.card.setContent(DESCRIPTIONS.get(value, ""))
