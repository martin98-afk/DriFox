# -*- coding: utf-8 -*-
"""SquircleAvatar — 椭方块形插件头像

仿照 plugins/qt_frontend/widgets/square_avatar.py 的 _SquareAvatar 实现：纯色圆角矩形 +
自适应字色加粗缩写。用于插件列表行，每个插件得到唯一的视觉标识（颜色由
名称 CRC32 哈希而来，缩写由智能规则提取）。

尺寸自适应：接受 font_size 参数，按 font_size * 1.7 缩放图标边长
（最低 20px）。字号变化时调用 set_font_size() 实时更新。

闭包约束（来自 plugin-manager 注释）：
- 不导入 plugins.conversation_engine.core 或 plugins.qt_frontend.widgets
- 不导入 plugins.foundation.utils.utils（避免与 Settings 单例耦合）
- 仅依赖 PyQt5 + stdlib

配色与宿主同源：色彩算法与 ``plugins.foundation.utils.project_meta.get_project_color`` 保持
一致（含主题感知明度）。为避免模块级耦合，走**函数内延迟导入 + 本地回退**：
宿主可用时直接复用其实现（消除双份算法漂移），不可用时回退本模块内联实现。
"""

import colorsys
import re
import zlib
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from PyQt5.QtCore import QObject, QRunnable, Qt, QUrl, QRectF, pyqtSignal
from PyQt5.QtGui import QColor, QImage, QImageReader, QPainter, QPixmap
from PyQt5.QtNetwork import QNetworkAccessManager, QNetworkRequest, QNetworkReply
from PyQt5.QtSvg import QSvgRenderer, QSvgWidget
from PyQt5.QtWidgets import QLabel, QVBoxLayout, QWidget
from drifox_zero.sdk import isDarkTheme


# ── 尺寸自适应常量 ──────────────────────────────────
# 图标边长 = max(20, int(font_size * 1.7))
# 12px 字体 → 20px 图标
# 14px 字体 → 23px 图标（默认）
# 16px 字体 → 27px 图标
# 18px 字体 → 30px 图标
_AVATAR_SIZE_RATIO = 1.7
_AVATAR_MIN_SIZE = 20

# ── 位图图标缩放缓存 ──
# QPixmap 解码 + SmoothTransformation 缩放实测 2.4ms/个（19 个已装图标
# 45.7ms，是插件市场首次打开的主要单项），而同一图标会在探索卡/列表行/
# 详情弹窗里重复出现。key 带 mtime/size，插件更新图标自动失效。
_SCALED_ICON_CACHE: dict = {}
_SCALED_ICON_CACHE_MAX = 256

# 超过该体积的图标走后台线程渲染：用户插件里实测有 5422x6201 / 567KB 的
# logo.png，PNG 解码不支持按目标尺寸抽稀，主线程同步解码 258ms。
_LARGE_ICON_BYTES = 300_000


def _icon_cache_key(path: Path, size: int, dpr: float) -> tuple:
    try:
        st = path.stat()
        return (str(path), st.st_mtime_ns, st.st_size, int(size), round(float(dpr), 2))
    except OSError:
        return (str(path), 0, 0, int(size), round(float(dpr), 2))


def _render_icon_image(path: Path, size: int, dpr: float):
    """把图标渲染成 QImage（纯渲染、不碰 QPixmap，可在工作线程调用）。

    SVG 用 QSvgRenderer 一次性渲好（QSvgWidget.load 每次 3.6ms）；位图用
    QImageReader 按目标尺寸解码（JPEG 走抽稀；PNG 全解码，超大图走异步）。
    """
    dpr = max(1.0, float(dpr))
    target = max(1, int(round(size * dpr)))
    if path.suffix.lower() == ".svg":
        renderer = QSvgRenderer(str(path))
        if not renderer.isValid():
            return None
        image = QImage(target, target, QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.Antialiasing, True)
        try:
            renderer.render(painter)
        finally:
            painter.end()
        return image
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    src = reader.size()
    if src.isValid():
        reader.setScaledSize(src.scaled(target, target, Qt.KeepAspectRatio))
    image = reader.read()
    return None if image.isNull() else image


def _scaled_icon_pixmap(path: Path, size: int, dpr: float):
    """按 (路径, mtime, 尺寸, dpr) 缓存缩放后的图标 pixmap；无效图返回 None。"""
    key = _icon_cache_key(path, size, dpr)
    cached = _SCALED_ICON_CACHE.get(key)
    if cached is not None:
        return cached
    image = _render_icon_image(path, size, dpr)
    if image is None:
        return None
    pixmap = QPixmap.fromImage(image)
    pixmap.setDevicePixelRatio(max(1.0, float(dpr)))
    if len(_SCALED_ICON_CACHE) >= _SCALED_ICON_CACHE_MAX:
        _SCALED_ICON_CACHE.clear()
    _SCALED_ICON_CACHE[key] = pixmap
    return pixmap


def _is_large_icon(path: Path) -> bool:
    """体积超阈值的位图图标走后台渲染（大 PNG 解码实测可达 258ms）。"""
    try:
        return path.suffix.lower() != ".svg" and path.stat().st_size > _LARGE_ICON_BYTES
    except OSError:
        return False


class _IconRenderBridge(QObject):
    """工作线程到主线程的图标渲染完成通知（跨线程只能走 signal）。"""

    done = pyqtSignal(str, object)  # (path_str, QImage)


_icon_bridge = None
_icon_pool = None


def _get_icon_bridge() -> "_IconRenderBridge":
    global _icon_bridge
    if _icon_bridge is None:
        _icon_bridge = _IconRenderBridge()
    return _icon_bridge


def _get_icon_pool():
    global _icon_pool
    if _icon_pool is None:
        from PyQt5.QtCore import QThreadPool

        _icon_pool = QThreadPool()
        _icon_pool.setMaxThreadCount(2)
    return _icon_pool


class _IconRenderTask(QRunnable):
    """后台渲染单个大图标，完成后 signal 回主线程回填。"""

    def __init__(self, path: Path, size: int, dpr: float):
        super().__init__()
        self._path = path
        self._size = size
        self._dpr = dpr

    def run(self):
        try:
            image = _render_icon_image(self._path, self._size, self._dpr)
        except Exception:  # noqa: BLE001 - 后台渲染失败回退头像
            image = None
        if image is not None:
            _get_icon_bridge().done.emit(str(self._path), image)


def _compute_avatar_size(font_size: int) -> int:
    """根据上下文字体大小计算头像边长（px）"""
    if font_size <= 0:
        return _AVATAR_MIN_SIZE
    return max(_AVATAR_MIN_SIZE, int(font_size * _AVATAR_SIZE_RATIO))


def extract_initials(name: str) -> str:
    """从插件名提取最多 2 个字符的缩写

    优先级：中文 > 分隔符（_/-/空格）> 驼峰/帕斯卡 > 前 2 字母大写。
    与 project_selector_card.extract_project_initials 行为一致。
    """
    if not name:
        return "??"

    # ── 中文：首个汉字 ──
    has_cjk = any("\u4e00" <= c <= "\u9fff" for c in name)
    if has_cjk:
        for c in name:
            if "\u4e00" <= c <= "\u9fff":
                return c
        return name[0]

    # ── 分隔符拆分（下划线/中划线/空格）──
    for delim in ("_", "-", " "):
        if delim in name:
            parts = [p for p in name.split(delim) if p]
            if len(parts) >= 2:
                return (parts[0][0] + parts[-1][0]).upper()
            name = parts[0]
            break

    # ── 驼峰/帕斯卡：拆分为词 ──
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1|\2", name)
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1|\2", s)
    words = [w for w in s.split("|") if w]

    if len(words) >= 2:
        return (words[0][0] + words[-1][0]).upper()

    # ── 普通单词：前 2 字母大写 ──
    if len(name) >= 2:
        return name[:2].upper()
    return name.upper()


def name_color(name: str, alpha: int = 255) -> str:
    """根据插件名计算固定 RGBA 颜色（HSL 全空间哈希 + 主题感知明度）

    与宿主 ``plugins.foundation.utils.project_meta.get_project_color`` 完全同源：优先委托
    宿主实现（含主题感知明度求解），宿主不可用时回退本地等价实现。
    历史上本函数是宿主算法的逐字副本（注释「算法完全一致」），双份实现
    在配色规则演进时会漂移；改为委托后单点维护。

    本地回退保留旧采样区间（H/S 全空间哈希，L ∈ [50%, 65%]），保证插件在
    独立环境下仍能取到稳定颜色（crc32 而非内置 hash()，免受 PYTHONHASHSEED
    随机化影响）。
    """
    try:
        from drifox_zero.sdk import get_project_color

        return get_project_color(name, alpha=alpha)
    except Exception:
        pass

    crc = zlib.crc32(name.encode("utf-8"))
    h = crc % 360
    s = 55 + ((crc >> 8) % 31)
    l = 50 + ((crc >> 16) % 16)

    r, g, b = colorsys.hls_to_rgb(h / 360.0, l / 100.0, s / 100.0)
    return f"rgba({int(round(r * 255))}, {int(round(g * 255))}, {int(round(b * 255))}, {alpha})"


def _avatar_text_color(color: str) -> QColor:
    """缩写字色恒白（用户决策 2026-10-12，与宿主 _SquareAvatar 同规）

    宿主 ``plugins.foundation.utils.project_meta.contrast_text_color`` 已随恒白决策删除：
    项目色被 get_project_color 双向 clamp 压进白字可读带（浅档白字≥5.1 /
    深档≥3.5），恒白即可读；自适应黑白曾致深色档头像出黑字。
    """
    return QColor("#ffffff")


class SquircleAvatar(QWidget):
    """椭方块形插件头像 — flat design squircle 风格

    纯色圆角矩形 + 自适应字色 1-2 字符缩写。QPainter 精确绘制，
    避免 QSS 在小尺寸下 border + border-radius 抗锯齿走样。

    尺寸自适应：
        构造时传入 font_size（如 14），按 font_size * 1.7 缩放图标边长。
        字号变化时调用 set_font_size() 实时更新，无需重建 widget。
    """

    def __init__(
        self,
        text: str,
        color: str,
        parent=None,
        size: int = 0,
        font_size: int = 0,
    ):
        """初始化头像

        Args:
            text: 缩写文字
            color: RGBA 颜色字符串
            parent: 父控件
            size: 显式尺寸（font_size > 0 时被忽略）
            font_size: 上下文字体大小（px），> 0 时按 1.7 倍放大作为图标尺寸
        """
        super().__init__(parent)
        self._text = text if text else "?"
        self._color = self._parse_rgba(color)
        self._text_color = _avatar_text_color(color)
        # size 优先级提升：显式 size > 0 时直接用（让 PluginIconWidget 等容器
        # 可以强制覆盖，避免与 SVG 图标尺寸不一致）
        if size > 0:
            self._size = size
        elif font_size > 0:
            self._size = _compute_avatar_size(font_size)
        else:
            self._size = _AVATAR_MIN_SIZE
        self._font_size = font_size if font_size > 0 else 0
        self._pix = None  # 渲染缓存（_cached_pixmap 维护）
        self._pix_key = None
        self.setFixedSize(self._size, self._size)

    @staticmethod
    def _parse_rgba(rgba_str: str) -> QColor:
        """解析 'rgba(r,g,b,a)' 为 QColor，失败回退灰色"""
        if rgba_str.startswith("#"):
            return QColor(rgba_str)
        try:
            m = re.match(
                r"rgba?\s*\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)"
                r"(?:\s*,\s*(\d+))?\s*\)",
                rgba_str,
            )
            if m:
                r, g, b = int(m.group(1)), int(m.group(2)), int(m.group(3))
                a = int(m.group(4)) if m.group(4) else 255
                return QColor(r, g, b, a)
        except Exception:
            pass
        return QColor(128, 128, 128)

    def set_avatar(self, text: str, color: str):
        """更新缩写和颜色（用于状态变化场景）"""
        self._text = extract_initials(text) if text else "?"
        self._color = self._parse_rgba(color)
        self._text_color = _avatar_text_color(color)
        self.update()

    def set_font_size(self, font_size: int):
        """根据上下文字体大小动态调整头像尺寸

        Args:
            font_size: 上下文字体大小（px），<= 0 时无操作
        """
        if font_size <= 0:
            return
        self._font_size = font_size
        new_size = _compute_avatar_size(font_size)
        if new_size != self._size:
            self._size = new_size
            self.setFixedSize(new_size, new_size)
            self.update()

    def set_size(self, size: int):
        """直接覆盖头像尺寸（用于与 SVG 图标尺寸对齐）

        注意：调用此方法后，set_font_size() 不再按 font_size 自动调整。
        若需恢复字号联动，请重新构造 SquircleAvatar。
        """
        if size <= 0 or size == self._size:
            return
        self._size = size
        self.setFixedSize(size, size)
        self.update()

    def _cached_pixmap(self):
        """渲染缓存：内容不变时复用 QPixmap，避免滚动每帧重绘矢量+文字

        列表滚动时视口内每行头像每帧都走 drawRoundedRect+drawText，
        基准中占比约 6%；缓存后 paintEvent 只剩一次 drawPixmap。
        """
        try:
            dpr = self.devicePixelRatioF()
        except RuntimeError:
            dpr = 1.0
        font = self.font()
        key = (self._text, self._color.rgba(), self._text_color.name(), self._size, dpr, font.family())
        if self._pix_key == key and self._pix is not None:
            return self._pix

        s = self._size
        pix = QPixmap(max(1, round(s * dpr)), max(1, round(s * dpr)))
        pix.setDevicePixelRatio(dpr)
        pix.fill(Qt.transparent)

        painter = QPainter(pix)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        # 微妙圆角（约 5px，like VS Code squircle）
        corner_radius = 5

        # 纯色填充背景
        painter.setPen(Qt.NoPen)
        painter.setBrush(self._color)
        painter.drawRoundedRect(QRectF(0, 0, s, s), corner_radius, corner_radius)

        # 居中缩写，字色按色块亮度自适应
        painter.setPen(self._text_color)
        # 字号按 size 比例缩放（参考源算法：14/24 ≈ 0.58）
        font.setPixelSize(max(8, self._size * 14 // 24))
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(QRectF(0, 0, s, s), Qt.AlignCenter, self._text)
        painter.end()

        self._pix = pix
        self._pix_key = key
        return pix

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._cached_pixmap())


# ── PluginIconWidget ──────────────────────────────────




# ── 远程 icon 解析 ──────────────────────────────────


# 共享 QNetworkAccessManager（Qt 推荐单例，避免每实例一连接池）
_icon_nam: Optional[QNetworkAccessManager] = None


def _get_icon_nam() -> QNetworkAccessManager:
    """获取/创建共享的 QNetworkAccessManager（用于异步下载 plugin icon）"""
    global _icon_nam
    if _icon_nam is None:
        _icon_nam = QNetworkAccessManager()
        # 跟随 Qt 事件循环自动清理（不显式 delete）
    return _icon_nam


def _icon_cache_dir() -> Path:
    """插件 icon 本地缓存目录（.drifox/cache/plugin_icons/）"""
    from .installer import _drifox_dir

    return _drifox_dir() / "cache" / "plugin_icons"


# ── 远程 icon 候选命名（兼容 claudecode 插件仓库 assets/ 约定）──

# claudecode 插件市场未强制 icon 字段，社区插件普遍把图标放在仓库
# assets/ 目录下（如 assets/icon.svg、assets/logo.png）。列表按常见度
# 排序，逐个尝试下载，404 则尝试下一个。
_ASSETS_ICON_CANDIDATES = (
    "assets/icon.svg",
    "assets/icon.png",
    "assets/logo.svg",
    "assets/logo.png",
    "assets/icon_dark.svg",
    "assets/icon_dark.png",
)


def _normalize_github_url(url: str) -> Optional[str]:
    """把各种 GitHub 地址归一化为 owner/repo（去掉协议、.git、子路径）

    支持：
    - https://github.com/foo/bar
    - https://github.com/foo/bar.git
    - git@github.com:foo/bar.git（ssh 简写，少见）
    """
    if not url:
        return None
    stripped = url.rstrip("/")
    # ssh: git@github.com:foo/bar.git
    if stripped.startswith("git@"):
        stripped = stripped.split("@", 1)[-1].replace(":", "/")
    p = urlparse(stripped)
    if p.netloc and "github.com" not in p.netloc:
        return None
    parts = p.path.strip("/").split("/")
    if len(parts) < 2:
        return None
    return "/".join(parts[:2]).removesuffix(".git")


def _resolve_plugin_repo(meta: dict) -> Optional[str]:
    """解析插件元数据对应的 GitHub 仓库（owner/repo）

    兼容三种 source 结构：
    1. DriFox git-subdir：{"type"/"source": "git-subdir", "url": "...", "path": "..."}
    2. claudecode github：{"source": "github", "repo": "owner/repo"}
    3. claudecode url：{"source": "url", "url": "https://github.com/foo/bar.git"}
    4. 相对路径字符串（如 "./plugins/xxx"）：需从 meta["_marketplace_source"] 反推仓库
    """
    src = meta.get("source")
    if isinstance(src, str):
        # 相对路径（claudecode marketplace 内部插件）：仓库来自市场源
        if not src.startswith("./"):
            return None
        mkt = meta.get("_marketplace_source") or {}
        mkt_type = mkt.get("source") or mkt.get("type", "")
        if mkt_type == "github":
            repo = mkt.get("repo", "")
            return _normalize_github_url(repo) or (repo if "/" in repo and "." not in repo.split("/")[0] else None)
        if mkt_type == "url":
            return _normalize_github_url(mkt.get("url", ""))
        return None

    if not isinstance(src, dict):
        return None

    src_type = src.get("source") or src.get("type", "")
    if src_type == "git-subdir":
        return _normalize_github_url(src.get("url", ""))
    if src_type == "github":
        return _normalize_github_url(src.get("repo", ""))
    if src_type == "url":
        return _normalize_github_url(src.get("url", ""))
    return None


def _resolve_plugin_subpath(meta: dict) -> str:
    """解析插件在仓库内的子路径（git-subdir 有 path；其余在仓库根）"""
    src = meta.get("source")
    if isinstance(src, dict):
        src_type = src.get("source") or src.get("type", "")
        if src_type == "git-subdir":
            return src.get("path", "").strip("/")
        if src_type in ("github", "url"):
            return ""
    elif isinstance(src, str) and src.startswith("./"):
        return src[2:].strip("/")
    return ""


def _resolve_plugin_ref(meta: dict) -> str:
    """解析插件引用的分支/标签（默认 main）

    claudecode 市场条目用 ``sha`` 锁定精确 commit（比 ref 更稳定，
    适用于 market 断言的一致性），优先取 sha；其次显式 ref。
    """
    src = meta.get("source")
    if isinstance(src, dict):
        sha = src.get("sha")
        if sha:
            return sha
        ref = src.get("ref")
        if ref:
            return ref
    return "main"


def resolve_remote_icon_urls(meta: dict) -> Optional[dict]:
    """从 marketplace 元数据构造 GitHub raw 图标 URL 或候选列表

    兼容 DriFox 与 claudecode 两套规范：
    - DriFox git-subdir：path 指向插件子目录，icon 字段指向插件内相对路径
    - claudecode github/url/相对路径：插件在仓库（子目录），图标在 assets/ 下
      （无 icon 字段时返回候选列表，由下载端逐项尝试）

    Returns:
        有 icon 字段：``{"light": "单 URL", "dark": "单 URL"}``（保持旧格式兼容）
        无 icon 字段但仓库可识别：``{"light": [候选URL...], "dark": [...]}``
        无法识别：None
    """
    repo = _resolve_plugin_repo(meta)
    if not repo:
        return None
    ref = _resolve_plugin_ref(meta)
    subpath = _resolve_plugin_subpath(meta)
    base = f"https://raw.githubusercontent.com/{repo}/{ref}"
    if subpath:
        base = f"{base}/{subpath}"

    icon_value = meta.get("icon")
    if not icon_value:
        # 无 icon 字段 → 候选列表（claudecode assets/ 约定 + 兼容 DriFox 根目录约定）
        candidates = _ASSETS_ICON_CANDIDATES + ("icon.svg", "icon_dark.svg", "icon.png")
        light = [f"{base}/{c}" for c in candidates]
        # dark 主题同样尝试候选列表（先试 icon_dark.*，再回退通用图）
        return {"light": light, "dark": list(light)}

    if isinstance(icon_value, str):
        return {"light": f"{base}/{icon_value}", "dark": f"{base}/{icon_value}"}
    if isinstance(icon_value, dict):
        out: dict = {}
        for theme in ("light", "dark"):
            p = icon_value.get(theme) or icon_value.get("light", "")
            if p:
                out[theme] = f"{base}/{p}"
        return out or None
    return None


# ── 远程 icon 缓存命中检测 ──────────────────────────────────

# 支持的缓存扩展名（含位图：claudecode assets/ 下 logo.png 等）
_ICON_CACHE_EXTS = (".svg", ".png", ".jpg", ".jpeg", ".webp")


def _cache_hit(name: str, theme: str) -> Optional[Path]:
    """检查插件指定主题的 icon 缓存是否存在（存在即返回路径）"""
    cache_dir = _icon_cache_dir()
    for ext in _ICON_CACHE_EXTS:
        cache = cache_dir / f"{name}__{theme}{ext}"
        if cache.is_file():
            return cache
    return None


# ── PluginIconWidget 扩展：远程 URL 支持 ──────────────────────────────────


class PluginIconWidget(QWidget):
    """插件图标组件：本地 SVG → 远程 SVG → SquircleAvatar fallback

    优先级：
    1. 本地 ``plugin_dir/icon.svg``（已安装插件走这条）
    2. 远程 URL + 本地缓存命中（未安装但 manifest 有 icon）
    3. 远程 URL 异步拉取（拉取完成后通过 signal 渲染）
    4. SquircleAvatar 缩写头像（兜底）

    尺寸自适应：font_size * 1.7，最低 20px。
    """

    # 下载完成 signal：theme, svg_bytes（bytes，外部可写盘/读字节流）
    iconDownloaded = pyqtSignal(str, bytes)
    # 下载失败 signal：theme, error_str
    iconFailed = pyqtSignal(str, str)

    # 单次下载传输超时（ms）：raw.githubusercontent 偶发挂起，避免 icon 永久停在缩写头像
    _ICON_TIMEOUT_MS = 15000
    # 候选列表穷尽后的整轮重试上限（网络抖动恢复窗口）
    _MAX_ICON_RETRIES = 3

    def __init__(
        self,
        plugin_dir: Optional[Path] = None,
        manifest: Optional[dict] = None,
        font_size: int = 0,
        parent=None,
        remote_urls: Optional[dict] = None,
        icon_size: int = 0,
    ):
        super().__init__(parent)
        self._plugin_dir = plugin_dir
        self._manifest = manifest or {}
        self._font_size = font_size
        # 兼容两种格式：{"light": "url"}（单 URL）或 {"light": ["url1", "url2"]}（候选列表）
        self._remote_urls = self._normalize_remote_urls(remote_urls or {})
        self._icon_size_override = icon_size  # 0 = 用 font_size 推导
        self._svg_widget: Optional["QSvgWidget"] = None
        # 位图渲染（claudecode assets/logo.png 等非 SVG 图标）
        self._bitmap_label: Optional["QLabel"] = None
        self._avatar: Optional[SquircleAvatar] = None
        # 异步下载相关
        self._inflight: dict[str, QNetworkReply] = {}
        self._pending_icon_path = ""  # 异步大图渲染的当前目标（回填时校验）
        # 每主题候选下载进度（theme → 当前候选索引，失败推进）
        self._pending_idx: dict[str, int] = {}
        # 每主题整轮重试次数（theme → 已重试轮数）
        self._retry_count: dict[str, int] = {}
        # 每主题实际发起请求的 URL（theme → url，缓存扩展名推断用，不受重建重置影响）
        self._inflight_url: dict[str, str] = {}
        self._setup_ui()

    @staticmethod
    def _normalize_remote_urls(urls: dict) -> dict[str, list[str]]:
        """把 remote_urls 统一为 {theme: [url, ...]}（str → 单元素列表）"""
        out: dict[str, list[str]] = {}
        for theme, value in urls.items():
            if isinstance(value, str):
                out[theme] = [value]
            elif isinstance(value, (list, tuple)):
                out[theme] = [u for u in value if u]
        return out

    def _resolve_local_icon(self) -> Optional[Path]:
        """解析本地 icon 路径（plugin_dir 已存在时调用）

        优先级：
        1. manifest.icon 显式路径（相对 plugin_dir）
        2. plugin_dir/icon.svg（DriFox 约定）
        3. plugin_dir/assets/ 下常见图标（claudecode 插件仓库约定，
           assets/icon.svg → logo.png 等，与远程候选保持一致）
        """
        if self._plugin_dir is None:
            return None
        raw = self._manifest.get("icon")
        theme = "dark" if isDarkTheme() else "light"
        if not raw:
            # 主题化：dark 优先 assets/icon_dark.*，light 反之（存在才用）
            themed_order = ("icon_dark.svg", "icon_dark.png") if theme == "dark" else ("icon.svg", "icon.png")
            for rel in themed_order:
                p = self._plugin_dir / rel
                if p.exists():
                    return p
            for rel in _ASSETS_ICON_CANDIDATES:
                p = self._plugin_dir / rel
                if p.exists():
                    return p
            default = self._plugin_dir / "icon.svg"
            return default if default.exists() else None
        if isinstance(raw, str):
            p = self._plugin_dir / raw
            return p if p.exists() else None
        if isinstance(raw, dict):
            path_str = raw.get(theme) or raw.get("light", "")
            if path_str:
                p = (self._plugin_dir / path_str).resolve()
                return p if p.exists() else None
        return None

    def _resolve_cached_remote(self) -> Optional[Path]:
        """解析远程 icon 缓存命中（plugin_dir 不存在但 remote_urls 提供时）

        按候选列表顺序逐项检查缓存（优先命中第一个存在的候选扩展名）。
        """
        if not self._remote_urls or not self._manifest:
            return None
        theme = "dark" if isDarkTheme() else "light"
        name = self._manifest.get("name", "?")
        candidates = self._remote_urls.get(theme) or self._remote_urls.get("light", [])
        # 按候选 URL 的扩展名查缓存：icon.svg → name__light.svg
        for url in candidates:
            ext = Path(urlparse(url).path).suffix or ".svg"
            if ext not in _ICON_CACHE_EXTS:
                ext = ".svg"
            cache = _icon_cache_dir() / f"{name}__{theme}{ext}"
            if cache.is_file():
                return cache
        # 兜底：任意扩展名命中（兼容旧缓存无扩展名信息）
        cached = _cache_hit(name, theme)
        if cached is not None:
            return cached
        # 单图插件切换主题时复用另一侧已下载的文件。独立深色候选不能命中浅色图。
        light = self._remote_urls.get("light")
        if light and (not self._remote_urls.get("dark") or self._remote_urls["dark"] == light):
            return _cache_hit(name, "light" if theme == "dark" else "dark")
        return None

    def _icon_size(self) -> int:
        # icon_size_override > 0 时直接用（如卡片行内需要放大图标）
        if self._icon_size_override > 0:
            return self._icon_size_override
        size = max(20, int(self._font_size * 1.7)) if self._font_size > 0 else 24
        return size

    def _show_svg(self, svg_path: Path):
        """在容器中渲染图标（SVG/位图统一走缩放后的 QPixmap 缓存）。

        [PERF] 原 SVG 路径每次 QSvgWidget.load 重新解析渲染（实测 3.6ms/个，
        插件市场首屏 26 个 SVG 累计 93ms）；改为 QSvgRenderer 一次性渲到
        pixmap 并按 (路径, mtime, 尺寸, dpr) 缓存，重复打开命中缓存 ≈0ms。
        """
        size = self._icon_size()
        pixmap = _scaled_icon_pixmap(svg_path, size, self.devicePixelRatioF())
        if pixmap is None:
            self._show_avatar()
            return
        self._show_pixmap(pixmap, size)

    def _show_pixmap(self, pixmap: QPixmap, size: int):
        """在容器中显示已缩放好的图标 pixmap（SVG 与位图共用）。"""
        from PyQt5.QtCore import Qt as _Qt

        if self._bitmap_label is None:
            self._clear_children()
            self._bitmap_label = QLabel(self)
            self._bitmap_label.setAlignment(_Qt.AlignCenter)
            self.layout().addWidget(self._bitmap_label)
        self._bitmap_label.setPixmap(pixmap)
        self._bitmap_label.setFixedSize(size, size)
        if self._avatar is not None:
            self._avatar.hide()
        if self._svg_widget is not None:
            self._svg_widget.hide()
        self._bitmap_label.show()

    def _show_bitmap(self, img_path: Path):
        """渲染位图图标（PNG/JPG，claudecode assets/ 下 logo.png 等）

        保持与 SVG 一致的尺寸表现：按 icon_size 等比缩放，居中显示。
        """
        size = self._icon_size()
        pixmap = _scaled_icon_pixmap(img_path, size, self.devicePixelRatioF())
        if pixmap is None:
            # 无效图片 → 回退 avatar
            self._show_avatar()
            return
        self._show_pixmap(pixmap, size)

    def _show_avatar(self):
        """在容器中渲染缩写头像（兜底）

        把 icon_size 传给 SquircleAvatar，保证有/无真实 SVG 时占位符与图标尺寸一致。
        """
        self._clear_children()
        plugin_name = self._manifest.get("name", "?")
        raw = self._manifest.get("display_name")
        display = plugin_name
        if isinstance(raw, dict):
            display = raw.get("zh") or next(
                (v for v in raw.values() if isinstance(v, str) and v.strip()), plugin_name
            )
        elif isinstance(raw, str) and raw.strip():
            display = raw.strip()
        self._avatar = SquircleAvatar(
            extract_initials(display or plugin_name),
            name_color(plugin_name),
            self,
            size=self._icon_size_override,
            font_size=self._font_size,
        )
        self.layout().addWidget(self._avatar)

    def _clear_children(self):
        while self.layout().count():
            item = self.layout().takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._svg_widget = None
        self._bitmap_label = None
        self._avatar = None

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        # 重建 = 新一轮会话：重置下载进度/重试计数（避免旧状态耗尽重试机会）
        self._pending_idx = {}
        self._retry_count = {}

        # 优先级 1：本地 SVG
        local = self._resolve_local_icon()
        if local is not None:
            if _is_large_icon(local):
                self._show_avatar()
                self._render_icon_async(local)
                return
            self._show_svg(local)
            return

        # 优先级 2：远程缓存命中
        cached = self._resolve_cached_remote()
        if cached is not None:
            if _is_large_icon(cached):
                self._show_avatar()
                self._render_icon_async(cached)
                return
            self._show_svg(cached)
            return

        # 优先级 3：远程但缓存未命中 → 先显示 avatar，启动异步下载
        self._show_avatar()
        self._kick_off_remote_download()

    def _render_icon_async(self, path: Path) -> None:
        """超大位图图标后台渲染：先显示缩写头像，完成后回填。

        用户插件里实测有 5422×6201 / 567KB 的 logo.png，PNG 解码不支持按目标
        尺寸抽稀，主线程同步解码 258ms（打开市场一次 250ms+ 阻塞的直接来源）。
        """
        size = self._icon_size()
        dpr = self.devicePixelRatioF()
        self._pending_icon_path = str(path)
        bridge = _get_icon_bridge()
        try:
            bridge.done.disconnect(self._on_async_icon)
        except TypeError:
            pass
        bridge.done.connect(self._on_async_icon)
        _get_icon_pool().start(_IconRenderTask(path, size, dpr))

    def _on_async_icon(self, path_str: str, image) -> None:
        """后台渲染完成：路径仍是当前图标才回填（防止翻滚动重建串图）。"""
        try:
            if path_str != getattr(self, "_pending_icon_path", ""):
                return
            if image is None:
                return
            dpr = max(1.0, float(self.devicePixelRatioF()))
            pixmap = QPixmap.fromImage(image)
            pixmap.setDevicePixelRatio(dpr)
            key = _icon_cache_key(Path(path_str), self._icon_size(), dpr)
            if len(_SCALED_ICON_CACHE) >= _SCALED_ICON_CACHE_MAX:
                _SCALED_ICON_CACHE.clear()
            _SCALED_ICON_CACHE[key] = pixmap
            self._show_pixmap(pixmap, self._icon_size())
        except RuntimeError:
            pass  # widget 已销毁

    def _kick_off_remote_download(self):
        """按当前主题发起一次远程下载（候选列表逐项尝试）

        去重：同 theme 已有 in-flight 则跳过。失败项由
        ``_on_download_finished`` 决定是否尝试下一个候选。
        """
        if not self._remote_urls:
            return
        theme = "dark" if isDarkTheme() else "light"
        candidates = self._remote_urls.get(theme) or self._remote_urls.get("light", [])
        if not candidates:
            return
        idx = self._pending_idx.get(theme, 0)
        if idx >= len(candidates):
            return  # 候选已穷尽
        url = candidates[idx]
        if theme in self._inflight:
            return  # 已在下载中
        nam = _get_icon_nam()
        req = QNetworkRequest(QUrl(url))
        req.setRawHeader(b"User-Agent", b"DriFox-PluginMarketplace/1.0")
        # 传输超时：连接挂起（raw.githubusercontent 偶发）时自动失败 → 走候选推进/重试
        req.setTransferTimeout(self._ICON_TIMEOUT_MS)
        reply = nam.get(req)
        self._inflight[theme] = reply
        self._inflight_url[theme] = url
        # finished 是 Qt 内置多态信号；reply 销毁时自动断连
        reply.finished.connect(lambda r=reply, t=theme: self._on_download_finished(r, t))

    def _on_download_finished(self, reply: "QNetworkReply", theme: str):
        """下载完成回调（成功 → 缓存并刷新 UI；失败 → 尝试下一候选）

        widget 可能已被销毁（异步回调触发时），需用 try/except 兜底
        避免污染 Qt 事件循环。

        性能优化：不在视口内时延迟到下一轮事件循环合并更新（避免
        多个下载同时完成触发频繁的 layout 重算导致滚动卡顿）。
        """
        try:
            self._inflight.pop(theme, None)
            if reply.error() != QNetworkReply.NoError:
                err = reply.errorString()
                reply.deleteLater()
                # 失败 → 尝试下一个候选（如 assets/icon.svg → assets/logo.png）
                self._try_next_candidate(theme, err)
                return
            data = bytes(reply.readAll())
            reply.deleteLater()
            if not data:
                self._try_next_candidate(theme, "empty response")
                return
            # 写缓存（按实际请求 URL 的扩展名命名，兼容 svg/png）
            name = self._manifest.get("name", "?")
            url = self._inflight_url.get(theme, "")
            self._inflight_url.pop(theme, None)
            ext = Path(urlparse(url).path).suffix.lower() if url else ".svg"
            if ext not in _ICON_CACHE_EXTS:
                ext = ".svg"
            cache = _icon_cache_dir() / f"{name}__{theme}{ext}"
            try:
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_bytes(data)
            except OSError:
                pass
            # 若当前主题匹配 → 立即替换 UI；不匹配则丢弃（主题切换时会重新加载）
            current_theme = "dark" if isDarkTheme() else "light"
            if theme == current_theme:
                self._apply_loaded_svg(cache)
            # 下载成功 → 重置该主题重试计数（下次失败从新窗口计）
            self._retry_count.pop(theme, None)
            self.iconDownloaded.emit(theme, data)
        except RuntimeError:
            # widget 已被 Qt 删除（C++ 对象已释放），静默忽略
            pass
        except Exception as e:
            # 其他未知错误，避免污染 Qt 事件循环（回调异常会向上冒泡到 Qt 主循环）
            import logging

            logging.getLogger(__name__).debug(f"[IconWidget] download callback error: {e}")

    def _try_next_candidate(self, theme: str, err: str):
        """下载失败 → 推进候选索引并重新发起（无下一个则整轮延迟重试）

        候选列表逐项尝试（如 assets/icon.svg → assets/logo.png）；
        全部候选失败后，若未超过重试上限则延迟整轮重试（网络抖动恢复），
        重试间隔递增（2s → 4s → 8s）；彻底失败才发 iconFailed 信号。
        """
        self._pending_idx[theme] = self._pending_idx.get(theme, 0) + 1
        candidates = self._remote_urls.get(theme) or self._remote_urls.get("light", [])
        if self._pending_idx[theme] < len(candidates):
            self._kick_off_remote_download()
            return
        # 候选已穷尽 → 整轮延迟重试（若未超上限）
        retries = self._retry_count.get(theme, 0)
        if retries < self._MAX_ICON_RETRIES:
            self._retry_count[theme] = retries + 1
            self._pending_idx[theme] = 0
            delay_ms = 2000 * (2 ** retries)  # 2s → 4s → 8s
            from PyQt5.QtCore import QTimer

            QTimer.singleShot(delay_ms, lambda t=theme: self._retry_download(t))
            return
        self.iconFailed.emit(theme, err)

    def _retry_download(self, theme: str):
        """延迟重试下载（widget 可能已销毁，静默兜底）"""
        try:
            self._kick_off_remote_download()
        except RuntimeError:
            # widget 已被 Qt 删除
            pass
        except Exception:
            pass

    def _apply_loaded_svg(self, cache_path: Path):
        """应用已下载的 SVG 到 UI

        性能策略：
        - widget 在视口内 → 立即更新（用户能看到）
        - widget 不可见或不在视口 → 延迟到下一轮事件循环批量合并
          （避免滚动过程中多个 widget 同时完成下载导致频繁 layout 重算）
        """
        if not self._should_update_inline():
            # 延后到下一轮事件循环批量应用（合并多次重绘）
            from PyQt5.QtCore import QTimer

            QTimer.singleShot(0, lambda p=cache_path: self._do_show_svg_safe(p))
            return
        self._do_show_svg_safe(cache_path)

    def _should_update_inline(self) -> bool:
        """判断是否可立即更新（widget 在视口内且可见）"""
        if not self.isVisible():
            return False
        # 检查父窗口是否正在滚动（通过 viewport 偏移粗略判断）
        # 简化：只检查自身可见性 + 父级链至少有一层可见
        parent = self.parent()
        while parent is not None:
            if not parent.isVisible():
                return False
            parent = parent.parent()
        return True

    def _do_show_svg_safe(self, cache_path: Path):
        """安全显示 SVG（已通过可见性检查或延迟到下轮）"""
        try:
            self._show_svg(cache_path)
        except RuntimeError:
            # widget 已被销毁
            pass

    def set_font_size(self, font_size: int):
        """更新字号并重建组件（主题切换时也调用此方法）

        若父级调用方传入了 icon_size 覆盖，应改用 set_icon_size()，否则
        这里会把覆盖值丢失。仅在父级未传覆盖值时使用本方法。
        """
        self._font_size = font_size
        self._setup_ui()

    def set_icon_size(self, icon_size: int):
        """直接覆盖图标尺寸（用于卡片行内放大等场景）"""
        self._icon_size_override = icon_size
        self._setup_ui()

    def reload_icon(self):
        """主题变化后刷新图标（深浅切换）"""
        self.set_font_size(self._font_size)
