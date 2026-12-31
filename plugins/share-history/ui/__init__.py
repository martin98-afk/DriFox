# -*- coding: utf-8 -*-
"""share-history UI 组件入口"""

import json
import zipfile

from loguru import logger

from . import db


def _create_page(parent=None, context=None):
    from .cards import ShareHistoryCard

    return ShareHistoryCard(parent=parent, context=context)


def register_ui(registry):
    from . import sync

    registry["ui.slots"](
        "register",
        slot="workbench:page",
        entry_id="share-history",
        label="分享记录",
        widget_class=_create_page,
        metadata={"order_hint": 20},
    )
    # 旧宿主自行写入与同步历史，插件只注册工作台，避免导出产生重复记录。
    if hasattr(registry, "register_sync_file"):
        registry.register_sync_file("share-history", "share_records", sync)
        registry.subscribe_event("share-history", "session.exported", _record_session)
        registry.subscribe_event("share-history", "project.exported", _record_project)
        # 兼容仅发布旧版分享事件的宿主。
        registry.subscribe_event("share-history", "share.exported", lambda event: db.insert_record(**event))
    logger.info("[share-history] UI components registered")


def _record_session(event):
    fmt = event["format"]
    db.insert_record(
        "session",
        event["title"],
        "md" if fmt == "markdown" else fmt,
        event["path"],
        event["url"],
        event["session_id"],
        {"project": event["project"], "msg_count": event["message_count"]},
    )


def _record_project(event):
    project = event["project"]
    extra = {}
    try:
        with zipfile.ZipFile(event["path"]) as archive:
            extra["session_count"] = json.loads(archive.read("project.json"))["session_count"]
    except (OSError, KeyError, TypeError, ValueError, zipfile.BadZipFile) as exc:
        logger.warning(f"[share-history] 读取项目包摘要失败: {exc}")
    db.insert_record("project", project, "drifox_project", event["path"], event["url"], project, extra)
