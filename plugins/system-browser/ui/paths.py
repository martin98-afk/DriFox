"""浏览器界面资源路径。旧目录和数据库的迁移由数据服务负责。"""

import os
from pathlib import Path

PLUGIN_NAME = "system-browser"


def _app_data_root() -> Path:
    """app_data 根：能力池 storage.data_dir → 回退 ~/.drifox"""
    try:
        from drifox_zero.sdk import get_app_data_dir

        return Path(get_app_data_dir()).resolve()
    except Exception:
        pass
    return Path(os.environ.get("DRIFOX_DATA_DIR") or Path.home() / ".drifox").resolve()


def data_dir() -> Path:
    from .data import library

    return Path(library("data_dir"))


def cache_root() -> Path:
    """<app_data>/cache/system-browser/：浏览器持久缓存根（随软件缓存目录）"""
    out = _app_data_root() / "cache" / PLUGIN_NAME
    out.mkdir(parents=True, exist_ok=True)
    return out


def profile_dir() -> Path:
    """持久化浏览器 profile（Cookie / localStorage / IndexedDB），跨会话保留登录态。"""
    out = cache_root() / "profile"
    out.mkdir(parents=True, exist_ok=True)
    return out


def cache_dir() -> Path:
    """Servo HTTP 磁盘缓存目录。"""
    out = cache_root() / "http"
    out.mkdir(parents=True, exist_ok=True)
    return out


def picks_dir() -> Path:
    return data_dir() / "picks"


def screenshots_dir() -> Path:
    return data_dir() / "screenshots"


def redirect_config_path() -> Path:
    return data_dir() / "browser-redirect.json"
