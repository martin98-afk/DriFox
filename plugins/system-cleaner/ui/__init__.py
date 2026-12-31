# -*- coding: utf-8 -*-
"""system-cleaner UI 组件入口"""

from loguru import logger


def _create_page(parent=None):
    from .cards import SystemCleanerCard

    return SystemCleanerCard(parent=parent)


def register_ui(registry):
    """注册 system-cleaner 的 UI 组件，子模块的换代由加载器按对象身份处理。"""
    # 注册浮动卡片（自动注册对应命令 /system-cleaner）
    registry["ui.slots"](
        "register",
        slot="card:floating",
        entry_id="system-cleaner",
        widget_class=_create_page,
        container="left",
        title="系统清理",
        default_visible=False,
        metadata={"sidebar_group": "custom"},
    )
    logger.info("[system-cleaner] UI components registered")
