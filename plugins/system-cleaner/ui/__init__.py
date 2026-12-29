# -*- coding: utf-8 -*-
"""system-cleaner UI 组件入口"""


from loguru import logger


def _create_page(parent=None):
    from .cards import SystemCleanerCard

    return SystemCleanerCard(parent=parent)


def register_ui(registry):
    """注册 system-cleaner 的 UI 组件，子模块的换代由加载器按对象身份处理。"""
    # 注册浮动卡片（自动注册对应命令 /system-cleaner）
    registry.register_floating_card(
        plugin_name="system-cleaner",
        card_id="system-cleaner",
        widget_class=_create_page,
        container="left",
        title="系统清理",
        default_visible=False,
        # 内置工具卡不占侧栏常驻区，收进「插件扩展」弹窗
        metadata={"sidebar_group": "custom"},
    )
    logger.info("[system-cleaner] UI components registered")
