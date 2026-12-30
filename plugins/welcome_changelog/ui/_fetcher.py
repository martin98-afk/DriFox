# -*- coding: utf-8 -*-
"""欢迎卡片「更新」tab — GitHub Releases 后台拉取 + 异步刷新派发。

线程模型：
- ``ChangelogFetcher`` 继承 ``QThread``，在子线程经能力池 ``net.http`` 拉取；
- 线程以结果字段交接数据，仅在 Qt 自带的 finished 信号到达主线程后刷新缓存和页面。
  不能用 run() 内提前发出的信号释放最后一个 QThread 引用。

模块级单例：
- ``_cache``：进程内缓存 ``{releases, fetched_at, etag}``
- ``_active_fetcher``：当前在跑的 fetcher（避免并发）
"""

from __future__ import annotations

import json
import threading
import time
from html import escape
from typing import List, Optional

from loguru import logger
from PyQt5.QtCore import QThread, Qt, pyqtSlot

_REPO = "martin98-afk/DriFox"
_CACHE_TTL = 3600  # 1h
_MAX_RELEASES = 20
_PLUGIN_NAME = "welcome_changelog"
_MODE_KEY = "changelog"

_cache: dict = {}  # {releases, fetched_at, etag, last_error}
_cache_lock = threading.Lock()
_active_fetcher: Optional["ChangelogFetcher"] = None
_fetcher_lock = threading.Lock()


def _caps(cap_id):
    """取某能力（无 ctx 场景统一走 sdk 的 caps_for，host 由宿主解析）。

    原实现自建 ``host=None`` 池并自报 ``declared={cap_id, ...}``：等于插件给
    自己发权限，manifest 声明永不生效。
    """
    from drifox_zero.sdk import caps_for

    return caps_for(cap_id)


def _publish_refresh() -> None:
    """主线程调用：派发刷新事件，MessageCard 订阅后对当前 mode 重渲染 body。"""
    try:
        ev = _caps("ui.events")
        if ev is None:
            return
        ev()["publish"](
            "welcome_tab_refreshed",
            mode_key=_MODE_KEY,
            plugin_name=_PLUGIN_NAME,
        )
    except Exception as e:
        logger.warning(f"[{_PLUGIN_NAME}] 派发刷新事件失败: {e}")


def get_cached_state() -> dict:
    """返回缓存当前状态供 render_func 决策。

    Returns:
        dict 含以下键：
          - ``releases``: list | None（命中有效缓存时为 list，否则 None）
          - ``last_error``: str | None（最近一次 fetcher 错误信息）
          - ``previous``: list（缓存过期后，重新加载期间仍可阅读的历史版本）
          - ``loading``: bool（fetcher 是否正在跑）
    """
    with _cache_lock:
        releases = None
        if _cache and (time.time() - _cache.get("fetched_at", 0)) < _CACHE_TTL:
            releases = list(_cache.get("releases") or [])
        last_error = _cache.get("last_error")
        previous = list(_cache.get("releases") or []) if releases is None else []
    with _fetcher_lock:
        loading = _active_fetcher is not None
    return {"releases": releases, "last_error": last_error, "loading": loading, "previous": previous}


def get_cached_releases() -> Optional[list]:
    """命中有效缓存返回 releases 列表；未命中 / 已过期返回 None。

    兼容旧调用方；新代码优先用 ``get_cached_state()`` 获取完整状态。
    """
    return get_cached_state()["releases"]


def start_fetch() -> None:
    """触发后台拉取（幂等：缓存有效 → 派发刷新；fetcher 在跑 → 跳过）。"""
    cached = get_cached_releases()
    if cached is not None:
        _publish_refresh()
        return
    _ensure_fetcher()


def retry_fetch(_content: str, _ctx: dict) -> None:
    """只重试失败的请求，连续点击不会并发刷新。"""
    with _cache_lock:
        if not _cache.pop("last_error", None):
            return
    _ensure_fetcher()
    _publish_refresh()


def _ensure_fetcher() -> None:
    """启动 fetcher；同一时刻只允许一个活动实例。"""
    global _active_fetcher
    with _fetcher_lock:
        if _active_fetcher is not None:
            return
        etag = _cache.get("etag", "")
        fetcher = ChangelogFetcher(etag=etag)
        fetcher.finished.connect(fetcher.deliver, Qt.ConnectionType.QueuedConnection)
        _active_fetcher = fetcher
    fetcher.start()


def _on_finished_main(payload: list) -> None:
    """304 也要续期并通知正在显示加载状态的页面。"""
    with _cache_lock:
        if payload:
            data = payload[0]
            _cache["releases"] = data["releases"]
            _cache["etag"] = data.get("etag", "")
        _cache.pop("last_error", None)
        _cache["fetched_at"] = time.time()
    _publish_refresh()


def _on_error_main(msg: str) -> None:
    """主线程槽：fetcher 错误回调。错误也派发刷新，让卡片展示错误占位。"""
    logger.warning(f"[{_PLUGIN_NAME}] 拉取失败: {msg}")
    with _cache_lock:
        _cache["last_error"] = msg
    _publish_refresh()


def clear_cache_for_tests() -> None:
    """测试钩子，等待模拟请求结束，忽略已排队的旧回执。"""
    global _active_fetcher
    with _fetcher_lock:
        worker, _active_fetcher = _active_fetcher, None
    if worker is not None:
        worker.wait()
    with _cache_lock:
        _cache.clear()


class ChangelogFetcher(QThread):
    """后台取数。QThread 对象本身属于创建它的主线程。"""

    @pyqtSlot()
    def deliver(self) -> None:
        global _active_fetcher
        with _fetcher_lock:
            if _active_fetcher is not self:
                return
            _active_fetcher = None
        if self._error:
            _on_error_main(self._error)
        else:
            _on_finished_main(self._payload)

    def __init__(self, etag: str = "", parent=None):
        super().__init__(parent)
        self._etag = etag
        self._payload: list[dict] = []
        self._error = ""
        # 能力函数在主线程取好，子线程只做调用（池构建会解析宿主窗口）
        try:
            self._request = _caps("net.http")
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[welcome_changelog] 取 net.http 能力失败: {e}")
            self._request = None

    @staticmethod
    def _header(resp_headers: dict, name: str) -> str:
        """不区分大小写取响应头（能力层返回的是普通 dict）。"""
        wanted = name.lower()
        for key, value in (resp_headers or {}).items():
            if str(key).lower() == wanted:
                return str(value)
        return ""

    def run(self) -> None:
        if not callable(self._request):
            self._error = "无法连接更新服务，请检查更新日志插件的网络权限。"
            return
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self._etag:
            headers["If-None-Match"] = self._etag
        url = f"https://api.github.com/repos/{_REPO}/releases?per_page=5"
        try:
            out = self._request(url, headers=headers, timeout=8.0)
            status = int(out.get("status") or 0)
        except Exception:
            self._error = "暂时无法连接 GitHub，请检查网络后重试。"
            return
        if status == 304:
            return
        if status == 429 or (status == 403 and "rate limit" in str(out.get("text")).lower()):
            self._error = "GitHub 暂时限制了请求次数，请稍后重试。"
            return
        if status != 200 or not out.get("ok"):
            self._error = "暂时无法获取更新日志，请检查网络后重试。"
            return
        try:
            data = json.loads(out.get("text") or "")
            if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
                raise ValueError
        except TypeError, ValueError:
            self._error = "更新日志格式异常，请稍后重试。"
            return
        new_etag = self._header(out.get("headers") or {}, "ETag")
        releases: List[dict] = []
        # 线程私有 markdown 实例（与 message_card 同源经验：全局 md 非线程安全，
        # 共享会偶发 0.4% 表格串扰 / 渲染失败）
        try:
            from markdown import Markdown

            md = Markdown(
                extensions=["fenced_code", "nl2br", "tables"],
                output_format="html5",
                safe=False,
            )
        except ImportError:
            md = None
        for item in data[:_MAX_RELEASES]:
            body_md = str(item.get("body") or "")
            if md is not None:
                try:
                    body_html = md.convert(body_md)
                except Exception:
                    body_html = escape(body_md).replace("\n", "<br>")
                md.reset()
            else:
                body_html = escape(body_md).replace("\n", "<br>")
            releases.append(
                {
                    "tag_name": str(item.get("tag_name") or ""),
                    "name": str(item.get("name") or ""),
                    "body_html": body_html,
                    "published_at": str(item.get("published_at") or ""),
                    "html_url": item.get("html_url", ""),
                }
            )
        self._payload = [{"releases": releases, "etag": new_etag}]
