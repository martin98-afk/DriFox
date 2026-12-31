# -*- coding: utf-8 -*-
"""市场图标的缩写、颜色、仓库元数据和磁盘缓存。推荐插件也复用 URL 解析。"""

import colorsys
import re
import zlib
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse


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


def _cache_hit(name: str, theme: str, candidates=()) -> Optional[Path]:
    """先按清单候选的扩展名顺序查找，再兼容其它格式的已有缓存。"""
    cache_dir = _icon_cache_dir()
    if isinstance(candidates, str):
        candidates = [candidates]
    preferred = (Path(urlparse(url).path).suffix.lower() for url in candidates)
    for ext in dict.fromkeys((*preferred, *_ICON_CACHE_EXTS)):
        if ext not in _ICON_CACHE_EXTS:
            continue
        cache = cache_dir / f"{name}__{theme}{ext}"
        if cache.is_file():
            return cache
    return None
