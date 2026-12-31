"""通过公开操作访问浏览器记录，不接受客户端传来的路径或 SQL 作为数据库入口。"""

from . import library

_OPERATIONS = {
    "data_dir": lambda: str(library.data_dir()),
    "save_password_index": library.save_password_index,
    "query_saved_passwords": library.query_saved_passwords,
    "get_saved_password_index": library.get_saved_password_index,
    "remove_saved_password_index": library.remove_saved_password_index,
    "add_bookmark": library.add_bookmark,
    "update_bookmark_icon": library.update_bookmark_icon,
    "remove_bookmark": library.remove_bookmark,
    "record_history": library.record_history,
    "upsert_download": library.upsert_download,
    "update_download_state": library.update_download_state,
    "query_history": library.query_history,
    "recent_web_pages": library.recent_web_pages,
    "query_bookmarks": library.query_bookmarks,
    "query_downloads": library.query_downloads,
    "clear_downloads": library.clear_downloads,
    "query_suggestions": library.query_suggestions,
    "search_history": library.search_history,
    "clear_history": library.clear_history,
}


def execute(operation, *args, **kwargs):
    return _OPERATIONS[operation](*args, **kwargs)


def register_services(pool):
    from drifox_zero.sdk import service_caller

    def request(operation, *args, **kwargs):
        if service_caller() != "system-browser":
            raise PermissionError("浏览器个人数据仅供浏览器插件访问")
        return execute(operation, *args, **kwargs)

    pool.provide("service.system-browser:library", request)
