# -*- coding: utf-8 -*-
"""
共享 QWebEngineProfile 管理模块。

所有 WebEngine 视图（消息渲染、差异对比）使用同一个 Profile，
共享 Chromium renderer 进程池与 in-memory 缓存。

注意：Profile 与 Chromium renderer 进程是两个不同的概念。
- Profile：逻辑分组，决定缓存/Cookie/Storage 等用户数据的共享范围。
- Renderer 进程：由 Chromium 按 site-instance 调度进共享进程池，同 profile
  的多张卡片（CodeWebViewer）通常聚类复用同一 renderer（perf 实测池内
  pids 恒长 1），并非每卡独立一个进程。

[PERF] 消息卡片通过本地 setHtml 渲染，无 HTTP 请求/cookie/localStorage 持久化需求。
带 parent 构造的 profile 是 off-the-record 的，HTTP 缓存天然在内存，不做磁盘缓存初始化。
"""

import os
from typing import TYPE_CHECKING, Optional

from PySide6.QtCore import QObject

if TYPE_CHECKING:
    from PySide6.QtWebEngineCore import QWebEngineProfile

# 模块级单例（QWebEngineProfile 延迟到工厂函数体内 import：本模块在启动链上，
# 避免未用 WebEngine 的入口连帮加载 QtWebEngineWidgets）
_shared_profile: Optional["QWebEngineProfile"] = None


def init_shared_web_profile(parent: Optional[QObject] = None) -> "QWebEngineProfile":
    """初始化共享 WebEngine Profile（应用启动时调用一次）。

    Args:
        parent: Profile 的 Qt 父对象，通常传入 QApplication 实例。

    Returns:
        已初始化的 QWebEngineProfile 实例。
    """
    from PySide6.QtWebEngineCore import QWebEngineProfile

    global _shared_profile
    if _shared_profile is not None:
        return _shared_profile

    # 使用匿名 profile（OTR）；所有卡片共享此单例 profile，复用 Chromium
    # renderer 进程池。
    #
    # [PERF] 磁盘 HTTP 缓存在 OTR profile 上并不生效（Chromium 不落盘，实测缓存
    # 目录常年 0 文件），而 setHttpCacheMaximumSize 会同步初始化缓存后端，在启动
    # 路径实测 1.1~1.3s。远程图片仍由进程内内存缓存覆盖（同会话滚动/重渲染命中）。
    profile = QWebEngineProfile(parent)
    profile.setPersistentCookiesPolicy(QWebEngineProfile.NoPersistentCookies)
    _apply_storage_path(profile)

    # [PERF] 消息卡渲染场景用不到的 Web 能力统一关闭（profile 级，所有 page 生效）：
    # - WebGL：聊天正文/欢迎卡 echarts 均为 canvas2D，不需要 WebGL context；
    # - PDF Viewer / Plugins：本地 setHtml 渲染无 PDF 内嵌/插件需求；
    # - ScrollAnimator：软件合成（--disable-gpu-compositing）下滚动动画
    #   每帧都走 CPU 光栅，关闭后滚轮直接步进，减少合成帧数、滚动更跟手。
    from PySide6.QtWebEngineCore import QWebEngineSettings

    web = profile.settings()
    web.setAttribute(QWebEngineSettings.WebAttribute.WebGLEnabled, False)
    web.setAttribute(QWebEngineSettings.WebAttribute.PdfViewerEnabled, False)
    web.setAttribute(QWebEngineSettings.WebAttribute.PluginsEnabled, False)
    web.setAttribute(QWebEngineSettings.WebAttribute.ScrollAnimatorEnabled, False)

    _shared_profile = profile
    return profile


def get_shared_web_profile() -> "QWebEngineProfile":
    """获取共享的 WebEngine Profile。

    Returns:
        QWebEngineProfile 实例。

    Raises:
        RuntimeError: 尚未调用 init_shared_web_profile()。
    """
    from PySide6.QtWebEngineCore import QWebEngineProfile

    if _shared_profile is None:
        raise RuntimeError("共享 WebEngine Profile 尚未初始化。请先在 main.py 中调用 init_shared_web_profile()。")
    return _shared_profile


def _resolve_cache_dir() -> str:
    """HTTP 磁盘缓存目录（失败返回空串 → 交给 Chromium 默认位置）。

    刻意用函数内延迟导入：本模块在启动早期被调用，避免模块级牵出重型依赖
    或循环导入。目录与 app.utils.utils.get_app_data_dir() 保持同源。
    """
    try:
        from app.utils.utils import get_app_data_dir

        return os.path.join(get_app_data_dir(), "cache", "webengine")
    except Exception:
        return ""


def _apply_storage_path(profile: "QWebEngineProfile") -> None:
    """固定持久化存储目录（localStorage/IndexedDB 落点，实测 5ms，不碰 HTTP 缓存后端）。"""
    from PySide6.QtWebEngineCore import QWebEngineProfile

    cache_dir = _resolve_cache_dir()
    if cache_dir:
        try:
            os.makedirs(cache_dir, exist_ok=True)
            profile.setPersistentStoragePath(cache_dir)
        except Exception:
            pass


def create_transient_web_profile(parent: Optional[QObject] = None) -> "QWebEngineProfile":
    """创建一次性 WebEngine Profile。

    该 profile 不使用持久化缓存和 cookies，适合短生命周期的预览窗口
    （差异对比、图表放大查看等）。
    """
    from PySide6.QtWebEngineCore import QWebEngineProfile

    profile = QWebEngineProfile(parent)
    profile.setHttpCacheType(QWebEngineProfile.MemoryHttpCache)
    profile.setPersistentCookiesPolicy(QWebEngineProfile.NoPersistentCookies)
    return profile
