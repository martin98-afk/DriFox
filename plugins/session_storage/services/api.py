"""本插件发布的进程内接口。实现按需加载，跨插件只能取得逐项列出的成员。"""

from drifox_zero.application import exports


def _databases():
    from ..utils import db_manager

    return exports(db_manager, "DatabaseManager")


def _history_manager():
    from ..utils import history_manager

    return exports(history_manager, "parse_team_members_snapshot")


def _repositories():
    from .. import store

    return exports(store, "ProjectWorkdirRepository", "SessionStore", "SubAgentLogRepository")


def _session_auto_archive():
    from ..utils import session_auto_archive

    return exports(session_auto_archive, "resolve_auto_archive_days")


def _project_transfer():
    from ..utils import project_transfer

    return exports(project_transfer, "download", "restore_files", "restore_target")


def _session_files():
    from ..store import session_repository

    return exports(
        session_repository,
        "SEND_IMAGE_TOTAL_BUDGET_BYTES",
        "merge_extras_into",
        "persist_image_chunks",
        "revive_vision_image_refs",
        omitted_image_placeholder="_omitted_image_placeholder",
        persist_vision_image_blocks_impl="_persist_vision_image_blocks_impl",
    )


def _session_preview():
    from ..utils import session_preview

    return exports(session_preview, "format_relative_time", "get_message_preview", "get_reply_preview")


def _session_records():
    from ..store import session_store

    return exports(session_store, "SessionStore")


def _storage():
    from ..contracts import storage

    return exports(storage, "SessionBulkGetCapability", "SessionStreamCapability")


def _storage_registry():
    from ..registries import storage_registry

    return exports(storage_registry, "StorageRegistry")


def _token_usage_stats():
    from ..utils import token_usage_stats

    return exports(token_usage_stats, "load_daily_usage")


def _image_utils():
    from ..utils import image_utils

    return exports(
        image_utils,
        "compress_data_uri",
        "compress_image_bytes",
        "compress_image_payload",
        "iter_decoded_image",
        "revoke_vision_blocks",
    )


def register(services):
    services.interface("image_utils", _image_utils)
    services.interface("databases", _databases)
    services.interface("history_manager", _history_manager)
    services.interface("repositories", _repositories)
    services.interface("session_auto_archive", _session_auto_archive)
    services.interface("session_files", _session_files)
    services.interface("project_transfer", _project_transfer)
    services.interface("session_preview", _session_preview)
    services.interface("session_records", _session_records)
    services.interface("storage", _storage)
    services.interface("storage_registry", _storage_registry)
    services.interface("token_usage_stats", _token_usage_stats)
