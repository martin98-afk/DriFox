# -*- coding: utf-8 -*-
"""share-history UI 组件入口"""

from loguru import logger


def register_ui(registry):
    from . import db, sync
    from .cards import ShareHistoryCard

    registry.register_workbench_tab(
        plugin_name="share-history",
        page_id="share-history",
        label="分享记录",
        widget_class=ShareHistoryCard,
        metadata={"order_hint": 20},
    )
    # 旧宿主自行写入与同步历史，插件只注册工作台，避免导出产生重复记录。
    if hasattr(registry, "register_sync_file"):
        registry.register_sync_file("share-history", "share_records", sync)
        registry.subscribe_event("share-history", "share.exported", lambda event: db.insert_record(**event))
    logger.info("[share-history] UI components registered")
