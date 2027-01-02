"""本插件发布的进程内接口。实现按需加载，跨插件只能取得逐项列出的成员。"""


def register(services):
    publish_module = services.local_interfaces(register)
    publish_module("attachments", "..utils.attachments", "original", "inline_block", "encode", "preview_chunks",
                   "history_text", "merge_history", "seed_history")
    publish_module(
        "image_utils",
        "..utils.image_utils",
        "compress_data_uri",
        "compact_batch_image",
        "compress_image_bytes",
        "compress_image_payload",
        "iter_decoded_image",
        "revoke_vision_blocks",
    )
    publish_module("databases", "..utils.db_manager", "DatabaseManager")
    publish_module("history_manager", "..utils.history_manager", "parse_team_members_snapshot")
    publish_module("session_auto_archive", "..utils.session_auto_archive", "resolve_auto_archive_days")
    publish_module(
        "session_files",
        "..store.session_repository",
        "SEND_IMAGE_TOTAL_BUDGET_BYTES",
        "merge_extras_into",
        "persist_image_chunks",
        "revive_vision_image_refs",
        omitted_image_placeholder="_omitted_image_placeholder",
        persist_vision_image_blocks_impl="_persist_vision_image_blocks_impl",
    )
    publish_module(
        "project_transfer", "..utils.project_transfer", "download", "downloaded_archive", "restore_files", "restore_target"
    )
    publish_module(
        "session_preview", "..utils.session_preview", "format_relative_time", "get_message_preview", "get_reply_preview"
    )
    publish_module("session_records", "..store.session_store", "SessionStore")
    publish_module("token_usage_stats", "..utils.token_usage_stats", "load_daily_usage")
