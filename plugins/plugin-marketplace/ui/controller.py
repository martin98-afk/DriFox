# -*- coding: utf-8 -*-
"""插件市场控制器：数据 / 状态 / 任务逻辑（不依赖 QWidget）。

Web 页面（page.py）只负责把 ``snapshot()`` 推给前端，并把前端 RPC 转发进来。
所有跨线程回调统一经 ``_Emitter``（Qt 信号）回到主线程，不在工作线程碰状态。
"""

from __future__ import annotations

import ast
import base64
import json
import mimetypes
import os
import random
import re
import secrets
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

from drifox_zero.deps_loader import check_host_compat, check_platform, host_version_string
from drifox_zero.sdk import plugin_display_name, use
from loguru import logger
from PyQt5.QtCore import QObject, QTimer, pyqtSignal

from . import cancel as _cancel
from . import review as grants
from ._squircle_avatar import extract_initials, name_color, resolve_remote_icon_urls
from .data import compare_versions
from .diagnostics import collect_diagnostics
from .downloads import get_downloads_fetcher
from .installer import _drifox_dir, get_installer
from .marketplace_manager import get_marketplace_manager
from .proxy import detect_system_proxy, get_proxy_config
from .records import get_records

extensions_manager = use("service.extension_host:manager")

# 取消标记：worker 把 InstallCancelled 走 error 通道时加此前缀，上层据此
# 区分「用户取消」与「真失败」（不回滚提示、不写失败记录）
_CANCELLED_MARK = "\x00cancelled\x00"

# 下载量实时查询开关（False = 暂时关闭，2026-08 决策）
_DOWNLOADS_LIVE_QUERY_ENABLED = False

_MAX_CONCURRENT_TASKS = 3
# 本地操作（卸载/启用/禁用）走独立通道：不占下载槽位，不被批量更新堵住
_MAX_CONCURRENT_LOCAL_TASKS = 2
_LOCAL_TASK_KINDS = ("enable", "disable", "uninstall")

_DEV_PLUGINS_DIR = Path(__file__).resolve().parent.parent.parent.parent / "plugins"

# 注册表引用由 MarketplacePage 初始化时注入，卸载时清除。
ui_registry = None

# ── 精选分组配置 ────────────────────────────────────────────

_EXPLORE_CATEGORY_LABELS = {
    "agent": "智能体",
    "lsp": "语言服务",
    "language": "语言",
    "mcp": "MCP 服务",
    "stats": "统计",
    "theme": "主题",
    "tool": "工具",
    "ui": "界面",
    "workflow": "工作流",
}
_EXPLORE_CATEGORY_ORDER = ["agent", "lsp", "language", "mcp", "stats", "theme", "tool", "ui", "workflow"]
_EXPLORE_GROUP_SIZE = 6

# 浏览页每次下发给前端的卡片数（3 列 × 8 行）：341 个插件全量下发 + 全量建 DOM 太慢
_PAGE_SIZE = 24

_UI_KIND_LABELS = {
    "window": "独立窗口",
    "card:floating": "浮动卡片",
    "settings": "设置卡片",
    "settings-tab": "设置页",
    "sidebar": "侧边栏项",
    "toolbar:input": "输入框按钮",
    "menu": "右键菜单",
    "message:content": "内容渲染器",
    "message:factory": "消息工厂",
    "welcome:tab": "欢迎页签",
    "workspace:page": "工作区页面",
    "workbench:page": "工作台页面",
    "titlebar:list": "标题栏列表",
}

_PROXY_MODES = (
    ("system", "系统代理"),
    ("prefix", "前缀加速站"),
    ("selfhost", "自建代理服务"),
    ("http", "HTTP 正向代理"),
)
_PROXY_TEXTS = {
    "system": "系统代理：自动读取系统全局代理（Windows 注册表 / 环境变量 / macOS），无需手填。\n未检测到时自动直连；代理工具开关「系统代理」后重新保存即可生效。",
    "prefix": "前缀加速站：填公共加速站地址，如 https://ghfast.top/。\n请求会自动拼接为 加速站地址 + 原 GitHub 链接。",
    "selfhost": "自建代理服务：填你自己部署的代理地址，如 https://my-proxy.deno.dev/。\n适合官方/公共加速站不可用的网络环境。",
    "http": "HTTP 正向代理：填代理工具地址（含端口），如 http://127.0.0.1:7890。\n需先启动 Clash 等代理工具。",
}
_PROXY_PLACEHOLDERS = {
    "system": "自动读取系统代理，无需填写",
    "prefix": "https://ghfast.top/",
    "selfhost": "https://my-proxy.deno.dev/",
    "http": "http://127.0.0.1:7890",
}

_ASSETS_ICON_CANDIDATES = (
    "assets/icon.svg",
    "assets/icon.png",
    "assets/logo.svg",
    "assets/logo.png",
    "assets/icon_dark.svg",
    "assets/icon_dark.png",
)

# ── 工具函数 ────────────────────────────────────────────────


def compute_tags(meta: dict) -> list:
    """合并 categories / category / keywords 为展示标签（去重）"""
    seen: set = set()
    tags: list = []
    for c in meta.get("categories", []) or []:
        if c and c not in seen:
            tags.append(c)
            seen.add(c)
    cat = meta.get("category")
    if isinstance(cat, str) and cat and cat not in seen:
        tags.append(cat)
        seen.add(cat)
    for k in meta.get("keywords", []) or []:
        if k and k not in seen:
            tags.append(k)
            seen.add(k)
    return tags


def compute_homepage(meta: dict) -> str:
    """解析插件官网 URL（homepage/website/url → source.repo → source.url）"""
    for key in ("homepage", "website", "url"):
        v = meta.get(key)
        if isinstance(v, str) and v.startswith(("http://", "https://")):
            return v
    source = meta.get("source", {}) or {}
    if not isinstance(source, dict):
        return ""
    repo = source.get("repo")
    if isinstance(repo, str) and repo:
        return f"https://github.com/{repo}"
    u = source.get("url", "")
    if isinstance(u, str) and u:
        if "raw.githubusercontent.com" in u:
            parts = u.replace("https://raw.githubusercontent.com/", "").split("/")
            if len(parts) >= 3:
                return f"https://github.com/{parts[0]}/{parts[1]}"
        return u.replace(".git", "")
    return ""


def find_local_plugin_path(name: str) -> Optional[Path]:
    """在本地插件目录查找指定名称的插件（仓库开发目录优先）"""
    if not name:
        return None
    dev = _DEV_PLUGINS_DIR / name
    if dev.is_dir():
        return dev
    drifox = _drifox_dir()
    for base in (drifox / "plugins", drifox / "plugins-disabled"):
        p = base / name
        if p.is_dir():
            return p
    return None


def _authored_by(meta: dict) -> tuple[str, str]:
    """返回 (作者名, 作者链接)"""
    author = meta.get("author", "")
    if isinstance(author, dict):
        return str(author.get("name") or author.get("title") or ""), str(author.get("url") or "")
    return (str(author) if author else ""), ""


def _ast_calls(py_file: Path) -> list:
    import ast

    try:
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
    except SyntaxError, ValueError, OSError:
        return []
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)]


def _kw_str(call, *names: str) -> Optional[str]:
    import ast

    for name in names:
        for kw in call.keywords:
            if kw.arg == name and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                return kw.value.value
    return None


def collect_plugin_contents(plugin_dir: Optional[Path]) -> dict:
    """收集已安装插件的组件内容清单（AST 静态提取，不导入模块）"""
    contents: dict = {"skills": [], "mcp": [], "commands": [], "agents": [], "hooks": [], "themes": []}
    if not plugin_dir or not isinstance(plugin_dir, Path):
        return {}

    skills_dir = plugin_dir / "skills"
    if skills_dir.is_dir():
        for child in sorted(skills_dir.iterdir()):
            if child.is_dir() and (child / "SKILL.md").exists():
                contents["skills"].append(child.name)

    mcp_file = plugin_dir / ".mcp.json"
    if mcp_file.exists():
        try:
            data = json.loads(mcp_file.read_text(encoding="utf-8"))
            contents["mcp"] = sorted((data.get("mcpServers", {}) or {}).keys())
        except Exception:
            pass

    commands_dir = plugin_dir / "commands"
    if commands_dir.is_dir():
        contents["commands"] = sorted(p.stem for p in commands_dir.glob("*.md"))

    agents_dir = plugin_dir / "agents"
    if agents_dir.is_dir():
        contents["agents"] = sorted(p.stem for p in agents_dir.glob("*.md"))

    hooks_file = plugin_dir / "hooks" / "hooks.json"
    if hooks_file.exists():
        try:
            data = json.loads(hooks_file.read_text(encoding="utf-8"))
            contents["hooks"] = sorted((data.get("hooks", {}) or {}).keys())
        except Exception:
            pass

    themes_dir = plugin_dir / "themes"
    if themes_dir.is_dir():
        contents["themes"] = sorted(p.name for p in themes_dir.iterdir() if p.is_dir())

    tools_dir = plugin_dir / "tools"
    if tools_dir.is_dir():
        tools_list: list = []
        for py in sorted(tools_dir.glob("*.py")):
            if py.name.startswith("_"):
                continue
            for call in _ast_calls(py):
                func = call.func
                if not (isinstance(func, ast.Attribute) and func.attr == "register" and call.args):
                    continue
                first = call.args[0]
                if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
                    continue
                name = first.value
                cn = _kw_str(call, "cn_name")
                tools_list.append(f"{cn}（{name}）" if cn else name)
        if tools_list:
            contents["tools"] = tools_list

    ui_init = plugin_dir / "ui" / "__init__.py"
    if ui_init.exists():
        ui_list: list = []
        for call in _ast_calls(ui_init):
            func = call.func
            if not call.args or not isinstance(call.args[0], ast.Constant) or call.args[0].value != "register":
                continue
            if not ((isinstance(func, ast.Subscript) and isinstance(func.slice, ast.Constant)
                     and func.slice.value == "ui.slots") or (isinstance(func, ast.Name) and func.id == "slots")):
                continue
            slot = _kw_str(call, "slot")
            if not slot:
                continue
            kind = _UI_KIND_LABELS.get(slot, _UI_KIND_LABELS.get(slot.partition(":")[0], slot))
            label = _kw_str(call, "title", "label", "entry_id")
            ui_list.append(f"{label}（{kind}）" if label else kind)
        if ui_list:
            contents["ui"] = ui_list

    return {k: v for k, v in contents.items() if v}


def _display_name(meta: dict) -> str:
    try:
        return plugin_display_name(meta) or meta.get("name", "") or ""
    except Exception:
        return meta.get("name", "") or ""


def _is_dark() -> bool:
    try:
        from drifox_zero.sdk import theme_manager

        return not theme_manager.is_light_theme()
    except Exception:
        return True


_ICON_MAX_BYTES = 64 * 1024
_ICON_SVG_MAX_BYTES = 256 * 1024
_ICON_MAX_EDGE = 128


def _shrink_icon_bitmap(raw: bytes) -> bytes:
    """把超大位图缩放到卡片所需分辨率以内，避免整图 base64 下发"""
    try:
        from PyQt5.QtCore import QBuffer, QByteArray, Qt
        from PyQt5.QtGui import QImage
    except ImportError:
        return b""
    img = QImage.fromData(raw)
    if img.isNull():
        return b""
    edge = _ICON_MAX_EDGE
    while edge >= 16:
        scaled = img.scaled(edge, edge, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QBuffer.WriteOnly)
        ok = scaled.save(buf, "PNG")
        buf.close()
        out = bytes(ba)
        if ok and out and len(out) <= _ICON_MAX_BYTES:
            return out
        edge = int(edge * 0.75)
    return b""


def _icon_data_uri(path: Optional[Path]) -> str:
    if path is None:
        return ""
    try:
        if not path.is_file():
            return ""
        raw = path.read_bytes()
        if not raw:
            return ""
        is_svg = path.suffix.lower() == ".svg"
        mime = mimetypes.guess_type(path.name)[0] or ""
        if is_svg or not mime:
            mime = "image/svg+xml" if is_svg else "image/png"
        limit = _ICON_SVG_MAX_BYTES if is_svg else _ICON_MAX_BYTES
        if len(raw) > limit:
            if is_svg:
                return ""
            raw = _shrink_icon_bitmap(raw)
            if not raw:
                return ""
            mime = "image/png"
        return "data:" + mime + ";base64," + base64.b64encode(raw).decode("ascii")
    except OSError:
        return ""


def _resolve_local_icon(plugin_dir: Optional[Path], manifest: Optional[dict], dark: bool) -> Optional[Path]:
    if plugin_dir is None:
        return None
    raw = (manifest or {}).get("icon")
    theme = "dark" if dark else "light"
    fallback_theme = "light" if dark else "dark"
    if not raw:
        themed = ("icon_dark.svg", "icon_dark.png") if dark else ("icon.svg", "icon.png")
        for rel in themed + _ASSETS_ICON_CANDIDATES + ("icon.svg", "icon.png"):
            p = plugin_dir / rel
            if p.is_file():
                return p
        return None
    if isinstance(raw, str):
        rels = [raw]
    elif isinstance(raw, dict):
        rels = [raw.get(theme) or "", raw.get(fallback_theme) or ""]
    else:
        return None
    for rel in rels:
        if rel:
            p = plugin_dir / rel
            if p.is_file():
                return p
    return None


def _resolve_cached_remote_icon(name: str, meta: dict, dark: bool) -> Optional[Path]:
    try:
        urls = resolve_remote_icon_urls(meta)
        if not urls:
            return None
        from . import _squircle_avatar as avatar_mod

        themes = ("dark", "light") if dark else ("light", "dark")
        for theme in themes:
            hit = avatar_mod._cache_hit(name, theme)
            if hit is not None:
                return hit
        return None
    except Exception:
        return None


def _text_color(secondary: bool = False) -> str:
    """仅保留给旧测试 / 状态文案的兼容色（Web 页面不用它着色）"""
    return "rgba(255,255,255,0.55)" if secondary else "rgba(255,255,255,0.9)"


# ── 安装前权限审查：远端清单（市场索引不带 capabilities 时兜底） ──

_REVIEW_MANIFEST_RELS = (".drifox-plugin/plugin.json", ".claude-plugin/plugin.json")


def review_manifest_urls(meta: dict) -> list:
    """市场条目 → 远端清单候选 URL（GitHub raw；复用图标解析的仓库/子路径推导）"""
    try:
        from ._squircle_avatar import (
            _resolve_plugin_ref,
            _resolve_plugin_repo,
            _resolve_plugin_subpath,
        )

        repo = _resolve_plugin_repo(meta)
        if not repo:
            return []
        ref = _resolve_plugin_ref(meta)
        sub = _resolve_plugin_subpath(meta)
    except Exception:  # noqa: BLE001
        return []
    base = f"https://raw.githubusercontent.com/{repo}/{ref}"
    if sub:
        base += f"/{sub}"
    return [f"{base}/{rel}" for rel in _REVIEW_MANIFEST_RELS]


def _pending_permission_review() -> dict:
    """清单还在拉取中的占位审查：前端显示「正在读取插件清单…」并禁用确认"""
    return {
        "declared": False,
        "compatibility_mode": False,
        "required": [],
        "high_risk": [],
        "unknown": [],
        "summary": [],
        "requires_confirmation": True,
        "pending": True,
    }


def _unknown_permission_review() -> dict:
    """远端清单读取失败：不能误报「未声明能力清单」，要说明是没读到"""
    return {
        "declared": False,
        "compatibility_mode": True,
        "required": [],
        "high_risk": [],
        "unknown": [],
        "summary": ["未能读取插件清单，无法核实权限。旧版插件可能访问当前入口的全部能力"],
        "requires_confirmation": True,
    }


# ── 工作线程信号桥 ──────────────────────────────────────────


@dataclass
class _UpdateBatch:
    targets: dict[str, dict]
    local: dict[str, dict]
    ticket: str = field(default_factory=lambda: secrets.token_hex(16))
    pending: set[str] = field(default_factory=set)
    # 只有新增权限的插件才接收单独的授权；其他插件沿用安装器的旧版上限。
    checks: dict[str, dict | None] = field(default_factory=dict)


class _Emitter(QObject):
    taskDone = pyqtSignal(object, bool)
    taskFailed = pyqtSignal(object, str)
    taskProgress = pyqtSignal(object, object, str)
    marketFetched = pyqtSignal(object, int)
    marketFailed = pyqtSignal(object, int)
    marketDone = pyqtSignal(int)
    marketError = pyqtSignal(str, int)
    statesScanned = pyqtSignal(object)
    sourceChecked = pyqtSignal(str, object, str)
    proxyTested = pyqtSignal(object)
    diagReady = pyqtSignal(str, str)
    depsDone = pyqtSignal(str, object)
    downloadsFetched = pyqtSignal(object)
    reviewFetched = pyqtSignal(str, str, object, str)  # key, name, manifest, err
    iconsFetched = pyqtSignal(str, str)  # name, theme


# ── 控制器 ──────────────────────────────────────────────────


class MarketplaceController(QObject):
    """插件市场状态与任务控制器（主线程调用；后台任务经 _Emitter 回主线程）。"""

    changed = pyqtSignal()  # 状态快照变化 → page 推 state 事件
    progress = pyqtSignal(object)  # 进度小包（高频，不触发全量快照）
    toast = pyqtSignal(object)  # {"text","tone"}
    proxy_status = pyqtSignal(object)  # {"ok","message"}
    detail_changed = pyqtSignal(object)  # {"name"} 详情内容变化（依赖装完等）
    install_review = pyqtSignal(object)  # {"name","review"}：远端清单到达后的最终审查

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._emitter = _Emitter(self)
        self._emitter.taskDone.connect(self._on_task_done)
        self._emitter.taskFailed.connect(self._on_task_error)
        self._emitter.taskProgress.connect(self._on_task_progress)
        self._emitter.marketFetched.connect(self._on_market_fetched)
        self._emitter.marketFailed.connect(self._on_market_failed)
        self._emitter.marketDone.connect(self._on_market_all_done)
        self._emitter.marketError.connect(self._on_refresh_error)
        self._emitter.statesScanned.connect(self._on_row_states_scanned)
        self._emitter.sourceChecked.connect(self._on_source_checked)
        self._emitter.proxyTested.connect(self._on_proxy_test_done)
        self._emitter.diagReady.connect(self._on_diagnostics_ready)
        self._emitter.depsDone.connect(self._on_deps_done)
        self._emitter.downloadsFetched.connect(self._on_downloads_fetched)
        self._emitter.reviewFetched.connect(self._on_review_fetched)
        self._emitter.iconsFetched.connect(self._on_icons_fetched)

        # 数据
        self._plugin_data: list = []
        self._all_plugins: list = []
        self._matched: list = []
        self._installed_set: set = set()
        self._version_map: dict = {}
        self._status_map: dict = {}
        self._local_extras_key = None
        self._local_extras_cache: list = []
        self._explore_sections: list = []
        self._tag_counts: dict = {}
        self._source_counts: dict = {}
        self._source_total: int = 0
        self._update_count: int = 0

        # 视图状态（由前端 set_view 驱动，随 snapshot 回传，view 销毁重建不丢）
        self._tab: str = "browse"
        self._current_filter: str = "featured"
        self._active_tags: set = set()
        self._tags_filtered: bool = False
        self._source_filter: str = ""
        self._active_sources: set = set()
        self._sources_filtered: bool = False
        self._sort_mode: str = "default"
        self._query: str = ""
        self._page_limit: int = _PAGE_SIZE
        self._permission_reviews: dict[str, dict] = {}
        self._review_targets: dict[str, str] = {}
        self._review_operations: dict[str, str] = {}
        self._review_plans: dict[str, list[dict]] = {}
        self._pending_reviews: dict[str, set[str]] = {}
        self._auto_installs: dict[str, str] = {}
        self._update_batch: _UpdateBatch | None = None
        self._local_reviews: dict[str, tuple[Path, dict]] = {}
        # 权限审查用的远端清单缓存（key = name@version）/ 拉取中 / 拉取失败
        self._review_manifest_cache: dict[str, dict] = {}
        self._review_fetching: set = set()
        self._review_manifest_failed: set = set()

        # 加载 / 渲染合并
        self._loading: bool = False
        self._failed_sources: set = set()
        self._worker_gen: int = 0
        self._render_pending: bool = False
        self._flush_timer: Optional[QTimer] = None
        self._initial_view_done: bool = False
        self._ever_shown: bool = False

        # 任务队列
        self._task_queue: list = []
        self._active_tasks: dict = {}
        self._task_active: bool = False
        self._active_task = None
        # 兼容旧字段（测试/外部探测）
        self._worker = None
        self._worker_thread = None

        # 行状态后台扫描
        self._rs_running: bool = False
        self._rs_pending: bool = False
        self._rs_fetch_thread = None
        self._rs_worker = None

        # 其它
        self._checking_sources: set = set()
        self._check_thread = None
        self._diagnostics_busy: bool = False
        self._icon_cache: dict = {}
        self._icons_fetching: set = set()
        self._icons_failed: set = set()
        self._icon_flush_timer: Optional[QTimer] = None
        self._local_path_cache: dict = {}
        self._dl_fetch_thread = None
        self._dl_fetch_pending: list = []
        self._dl_worker = None
        self._fetch_worker = None

    # ── 对外：生命周期 ──────────────────────────────────────

    def show(self) -> None:
        """页面显示：首次进精选并扫本地状态，随后后台拉取市场"""
        if not self._ever_shown:
            self._ever_shown = True
            self._current_filter = "featured"
            self._refresh_local_state()
        self._async_refresh(force=False)

    def refresh(self, force: bool = False) -> None:
        self._async_refresh(force=bool(force))

    def reshuffle_explore(self) -> None:
        self._rebuild_explore()
        self.changed.emit()

    # ── 视图状态 ────────────────────────────────────────────

    _VALID_TABS = ("browse", "markets", "proxy")
    _VALID_FILTERS = ("featured", "all", "installed", "uninstalled", "updates")
    _VALID_SORTS = ("default", "downloads", "name_asc", "name_desc")

    def set_view(self, fields: dict) -> None:
        """更新前端视图状态（tab/filter/query/sort/active_tags/active_sources/…）"""
        f = fields or {}
        if "tab" in f and f["tab"] in self._VALID_TABS:
            self._tab = str(f["tab"])
        explicit_filter = "filter" in f and f["filter"] in self._VALID_FILTERS
        if explicit_filter:
            self._current_filter = str(f["filter"])
        if "query" in f:
            new_query = str(f["query"] or "").strip()
            self._query = new_query
            # 精选页输入搜索：跳到「全部」并清掉标签/来源筛选（旧行为）
            if new_query and not explicit_filter and self._current_filter == "featured":
                self._current_filter = "all"
                self._active_tags = set()
                self._tags_filtered = False
                self._source_filter = ""
                self._active_sources = set()
                self._sources_filtered = False
        if "active_tags" in f:
            tags = f.get("active_tags") or []
            self._active_tags = {str(t) for t in tags if t}
        if "tags_filtered" in f:
            # 「默认全选」与「全部取消」的 active_tags 都是空集，用开关区分
            self._tags_filtered = bool(f.get("tags_filtered"))
        if "source_filter" in f:
            self._source_filter = str(f.get("source_filter") or "")
        if "active_sources" in f:
            srcs = f.get("active_sources") or []
            self._active_sources = {str(s) for s in srcs if s}
        if "sources_filtered" in f:
            self._sources_filtered = bool(f.get("sources_filtered"))
        if "sort" in f and f["sort"] in self._VALID_SORTS:
            self._sort_mode = str(f["sort"])
        self._page_limit = _PAGE_SIZE
        self._recompute_view()
        self.changed.emit()

    def load_more(self) -> dict:
        """浏览页加载下一页：只扩大窗口，已匹配结果不变"""
        if self._page_limit >= len(self._matched):
            return {"ok": True, "has_more": False}
        self._page_limit += _PAGE_SIZE
        self.changed.emit()
        return {"ok": True, "has_more": self._page_limit < len(self._matched)}

    # ── 市场数据拉取 ────────────────────────────────────────

    def _async_refresh(self, force: bool = False) -> None:
        self._set_loading(True)
        self._failed_sources = set()
        self._worker_gen += 1
        gen = self._worker_gen

        def _work():
            mgr = get_marketplace_manager()
            try:
                sources = mgr.get_sources()
            except Exception as e:  # noqa: BLE001
                self._emitter.marketError.emit(f"{e}\n{traceback.format_exc()}", gen)
                self._emitter.marketDone.emit(gen)
                return
            failed: list = []
            if not sources:
                self._emitter.marketDone.emit(gen)
                return
            try:
                max_workers = min(4, len(sources))
                with ThreadPoolExecutor(max_workers=max_workers) as pool:
                    futures = {pool.submit(mgr.fetch_marketplace, src, force): src for src in sources}
                    for fut in as_completed(futures):
                        src = futures[fut]
                        try:
                            data = fut.result()
                        except Exception as e:  # noqa: BLE001
                            failed.append(src.get("name", ""))
                            logger.warning(f"[Marketplace] 拉取 {src.get('name')} 失败: {e}")
                            continue
                        if not isinstance(data, dict) or data.get("_error"):
                            failed.append(src.get("name", ""))
                            continue
                        self._emitter.marketFetched.emit(data, gen)
            except Exception as e:  # noqa: BLE001
                self._emitter.marketError.emit(f"{e}\n{traceback.format_exc()}", gen)
            if failed:
                self._emitter.marketFailed.emit(failed, gen)
            self._emitter.marketDone.emit(gen)

        threading.Thread(target=_work, daemon=True, name="marketplace-fetch").start()

    def _on_market_fetched(self, market_data: dict, gen: int) -> None:
        if gen != self._worker_gen:
            return
        self._merge_market_data(market_data)

    def _on_market_failed(self, failed: list, gen: int) -> None:
        if gen != self._worker_gen:
            return
        self._failed_sources = set(failed or [])
        self.changed.emit()

    def _on_market_all_done(self, gen: int) -> None:
        if gen != self._worker_gen:
            return
        if self._render_pending:
            self._flush_render()
        self._set_loading(False)
        if not self._all_plugins and not self._loading:
            self.changed.emit()

    def _on_refresh_error(self, err: str, gen: int) -> None:
        logger.warning(f"[Marketplace] 市场拉取错误: {err[:160]}")

    def _set_loading(self, loading: bool) -> None:
        self._loading = bool(loading)
        self.changed.emit()

    def _merge_market_data(self, market_data: dict) -> None:
        """合并单个市场数据到 _plugin_data 并触发渲染调度"""
        market_name = market_data.get("_marketplace") or market_data.get("name", "")
        plugins = market_data.get("plugins", []) or []
        try:
            local_manifests = get_installer().get_manifest_map()
        except Exception:
            local_manifests = {}
        if local_manifests:
            for p in plugins:
                if p.get("display_name"):
                    continue
                lm = local_manifests.get(p.get("name"))
                if lm and lm.get("display_name"):
                    p["display_name"] = lm["display_name"]
        for p in plugins:
            p["_marketplace"] = market_name
        old = self._plugin_data
        merged = [p for p in old if p.get("_marketplace") != market_name]
        merged.extend(plugins)
        self._plugin_data = merged
        self._schedule_render()

    def _schedule_render(self) -> None:
        if self._render_pending:
            return
        self._render_pending = True
        if self._flush_timer is None:
            self._flush_timer = QTimer(self)
            self._flush_timer.setSingleShot(True)
            self._flush_timer.setInterval(80)
            self._flush_timer.timeout.connect(self._flush_render)
        self._flush_timer.start()

    def _flush_render(self) -> None:
        if not self._render_pending:
            return
        self._render_pending = False
        self._initial_view_done = True
        self._render_plugins(self._plugin_data)

    # ── 本地状态 ────────────────────────────────────────────

    def _refresh_local_state(self) -> None:
        """扫描本地已装插件状态并刷新视图（不依赖远程数据）"""
        inst = get_installer()
        inst_map = inst.get_installed_map()
        self._installed_set = set(inst_map)
        self._version_map = inst_map
        self._status_map = inst.get_status_map()
        self._recompute_view()
        self.changed.emit()

    def _render_plugins(self, plugins: list, auto_fill: bool = True) -> None:
        """按最新市场数据刷新全量列表（data_changed 时重建精选/计数）"""
        del auto_fill
        self._local_path_cache.clear()
        self._local_extras_key = None
        for p in plugins:
            if "_cached_tags" not in p:
                p["_cached_tags"] = compute_tags(p)
        inst = get_installer()
        inst_map = inst.get_installed_map()
        self._installed_set = set(inst_map)
        self._version_map = inst_map
        self._status_map = inst.get_status_map()

        data_changed = not self._all_plugins or not self._plugins_same(self._all_plugins, plugins)
        if data_changed:
            self._all_plugins = plugins
            self._rebuild_explore()
        self._schedule_downloads_fetch(self._all_plugins)
        self._recompute_view()
        self.changed.emit()

    def _view_plugins(self) -> list:
        return list(self._all_plugins or []) + self._build_local_extra_plugins()

    def _recompute_view(self) -> None:
        query = self._query.strip().lower()
        filter_mode = self._current_filter
        view_plugins = self._view_plugins()
        matched = [p for p in view_plugins if self._plugin_matches(p, query, filter_mode)]
        self._apply_sort(matched)
        self._matched = matched
        self._refresh_filter_counts(view_plugins)
        self._update_update_badge()

    @staticmethod
    def _plugins_same(old: list, new: list) -> bool:
        if old is new:
            return True
        if len(old) != len(new):
            return False
        for a, b in zip(old, new):
            if (
                a.get("name") != b.get("name")
                or a.get("version") != b.get("version")
                or a.get("description") != b.get("description")
            ):
                return False
        return True

    def _has_update(self, p: dict, installed: bool) -> bool:
        if not installed:
            return False
        local_ver = self._version_map.get(p.get("name", ""))
        remote_ver = p.get("version", "")
        if not local_ver or not remote_ver:
            return False
        return compare_versions(local_ver, remote_ver) < 0

    def _row_state(self, p: dict) -> tuple:
        name = p.get("name", "")
        installed = name in self._installed_set
        status = self._status_map.get(name, "")
        return installed, self._has_update(p, installed), self._version_map.get(name), status

    # ── 本地插件补全 ────────────────────────────────────────

    def _build_local_extra_plugins(self) -> list:
        sm = get_installer().get_status_map()
        market_names = frozenset(p.get("name", "") for p in self._all_plugins)
        cache_key = (sm, market_names)
        if self._local_extras_key == cache_key:
            return self._local_extras_cache
        extras = []
        for name, status in sm.items():
            if name in market_names:
                continue
            meta = self._build_local_meta(name, status)
            if meta is not None:
                extras.append(meta)
        self._local_extras_key = cache_key
        self._local_extras_cache = extras
        return extras

    def _build_local_meta(self, name: str, status: str) -> Optional[dict]:
        path = find_local_plugin_path(name)
        if path is None:
            return None
        meta: dict = {
            "name": name,
            "description": "",
            "version": self._version_map.get(name) or "",
            "author": "",
            "license": "",
            "categories": [],
            "keywords": [],
            "homepage": "",
            "_local_only": True,
            "_status": status,
            "_marketplace": "本地",
            "display_name": {},
        }
        try:
            for _meta_dir in (".drifox-plugin", ".claude-plugin"):
                mp = path / _meta_dir / "plugin.json"
                if mp.exists():
                    m = json.loads(mp.read_text(encoding="utf-8"))
                    meta["description"] = m.get("description", "")
                    meta["display_name"] = m.get("display_name") or {}
                    meta["author"] = (
                        m.get("author", {}).get("name", "")
                        if isinstance(m.get("author"), dict)
                        else m.get("author", "")
                    )
                    meta["license"] = m.get("license", "")
                    meta["categories"] = m.get("categories", []) or []
                    meta["keywords"] = m.get("keywords", []) or []
                    meta["homepage"] = m.get("homepage", "")
                    if isinstance(m.get("capabilities"), list):
                        meta["capabilities"] = m["capabilities"]
                    if m.get("icon") is not None:
                        meta["icon"] = m.get("icon")
                    if m.get("platforms") is not None:
                        meta["platforms"] = m.get("platforms")
                    if m.get("min_host_version") is not None:
                        meta["min_host_version"] = m.get("min_host_version")
                    break
        except Exception:
            pass
        meta["_cached_tags"] = compute_tags(meta)
        return meta

    def _build_local_meta_bg(self, name: str, status: str, version_map: dict) -> Optional[dict]:
        path = find_local_plugin_path(name)
        if path is None:
            return None
        meta: dict = {
            "name": name,
            "description": "",
            "version": version_map.get(name) or "",
            "author": "",
            "license": "",
            "categories": [],
            "keywords": [],
            "homepage": "",
            "_local_only": True,
            "_status": status,
            "_marketplace": "本地",
            "display_name": {},
        }
        try:
            for _meta_dir in (".drifox-plugin", ".claude-plugin"):
                mp = path / _meta_dir / "plugin.json"
                if mp.exists():
                    m = json.loads(mp.read_text(encoding="utf-8"))
                    meta["description"] = m.get("description", "")
                    meta["display_name"] = m.get("display_name") or {}
                    meta["author"] = (
                        m.get("author", {}).get("name", "")
                        if isinstance(m.get("author"), dict)
                        else m.get("author", "")
                    )
                    meta["license"] = m.get("license", "")
                    meta["categories"] = m.get("categories", []) or []
                    meta["keywords"] = m.get("keywords", []) or []
                    meta["homepage"] = m.get("homepage", "")
                    if isinstance(m.get("capabilities"), list):
                        meta["capabilities"] = m["capabilities"]
                    break
        except Exception:
            pass
        meta["_cached_tags"] = compute_tags(meta)
        return meta

    def _build_local_extra_plugins_bg(self, status_map: dict, market_names: frozenset, version_map: dict) -> list:
        extras = []
        for name, status in status_map.items():
            if name in market_names:
                continue
            meta = self._build_local_meta_bg(name, status, version_map)
            if meta is not None:
                extras.append(meta)
        return extras

    # ── 过滤 / 排序 / 精选分组 ──────────────────────────────

    def _plugin_matches(self, p: dict, query: str, filter_mode: str) -> bool:
        name = p.get("name", "")
        display = _display_name(p)
        if query:
            if (
                query not in name.lower()
                and query not in display.lower()
                and query not in (p.get("description", "")).lower()
            ):
                tags = p.get("_cached_tags", [])
                if not any(query in str(t).lower() for t in tags):
                    return False
        tags = set(p.get("_cached_tags", []) or [])
        if (self._tags_filtered or self._active_tags) and not (tags & self._active_tags):
            return False
        source_filter = getattr(self, "_source_filter", "")
        if source_filter and p.get("_marketplace", "") != source_filter:
            return False
        if self._sources_filtered or self._active_sources:
            marketplace = p.get("_marketplace", "") or "未知"
            if marketplace not in self._active_sources:
                return False
        installed = name in self._installed_set
        has_update = self._has_update(p, installed)
        if filter_mode == "installed" and not installed:
            return False
        if filter_mode == "uninstalled" and installed:
            return False
        if filter_mode == "updates" and not has_update:
            return False
        return True

    def _apply_sort(self, matched: list) -> None:
        mode = getattr(self, "_sort_mode", "default")
        if mode == "name_asc":
            matched.sort(key=lambda p: (p.get("name", "") or "").lower())
        elif mode == "name_desc":
            matched.sort(key=lambda p: (p.get("name", "") or "").lower(), reverse=True)
        elif mode == "downloads":
            matched.sort(key=lambda p: p.get("downloads", 0) or 0, reverse=True)
        elif query := self._query.strip().lower():
            # 仅调整默认搜索顺序，同一优先级沿用市场顺序，保留简介和标签命中。
            def relevance(plugin):
                names = (plugin["name"].lower(), _display_name(plugin).lower())
                if query in names:
                    return 0
                if any(name.startswith(query) for name in names):
                    return 1
                return 2 if any(query in name for name in names) else 3

            matched.sort(key=relevance)

    def _rebuild_explore(self) -> None:
        """精选分组：随机 3 个分类，每组按下载量 Top N；无分类兜底「全部插件」"""
        self._explore_sections = []
        view_plugins = list(self._all_plugins or [])
        if not view_plugins:
            return
        by_cat: dict = {}
        for p in view_plugins:
            for cat in (p.get("categories") or []) or []:
                by_cat.setdefault(cat, []).append(p)
        cats = [c for c in _EXPLORE_CATEGORY_ORDER if c in by_cat]
        cats += sorted(c for c in by_cat if c not in _EXPLORE_CATEGORY_ORDER)
        random.shuffle(cats)
        cats = cats[:3]
        for cat in cats:
            group = sorted(by_cat[cat], key=lambda p: p.get("downloads", 0) or 0, reverse=True)
            total = len(group)
            group = group[:_EXPLORE_GROUP_SIZE]
            label = _EXPLORE_CATEGORY_LABELS.get(cat, cat)
            self._explore_sections.append(
                {
                    "title": label,
                    "count": total,
                    "tag": cat,
                    "plugins": [p.get("name", "") for p in group],
                }
            )
        if not self._explore_sections:
            self._explore_sections.append(
                {
                    "title": "全部插件",
                    "count": len(view_plugins),
                    "tag": None,
                    "plugins": [p.get("name", "") for p in view_plugins],
                }
            )

    def _refresh_filter_counts(self, view_plugins: list) -> None:
        fm = self._current_filter

        def _in_tab(p: dict) -> bool:
            name = p.get("name", "")
            installed = name in self._installed_set
            if fm == "installed":
                return installed
            if fm == "uninstalled":
                return not installed
            if fm == "updates":
                return installed and self._has_update(p, installed)
            return True

        tab_plugins = [p for p in view_plugins if _in_tab(p)]
        sources: dict = {}
        tags: dict = {}
        for p in tab_plugins:
            src = p.get("_marketplace", "") or "未知"
            sources[src] = sources.get(src, 0) + 1
            for t in p.get("_cached_tags", []) or []:
                if t:
                    tags[t] = tags.get(t, 0) + 1
        self._source_counts = sources
        self._source_total = len(tab_plugins)
        self._tag_counts = tags

    def _update_update_badge(self) -> None:
        pending = 0
        for p in self._all_plugins or []:
            if p.get("name") in self._installed_set and self._has_update(p, True):
                pending += 1
        self._update_count = pending
        try:
            from . import sync_sidebar_badge_count

            sync_sidebar_badge_count(pending)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[Marketplace] 侧栏计数刷新失败: {e}")

    # ── 社区插件下载量查询（开关默认关闭） ──────────────────

    def _schedule_downloads_fetch(self, plugins: list) -> None:
        if not _DOWNLOADS_LIVE_QUERY_ENABLED:
            return
        missing = [p for p in plugins if not p.get("downloads")]
        if not missing:
            return
        names = [p["name"] for p in missing if p.get("name")]
        if self._dl_fetch_thread is not None:
            pending = list(getattr(self, "_dl_fetch_pending", []) or [])
            self._dl_fetch_pending = list(dict.fromkeys(pending + names))
            return
        fetcher = get_downloads_fetcher()
        self._dl_fetch_pending = list(names)

        def _work():
            try:
                result = fetcher.fetch_missing(list(self._dl_fetch_pending))
            except Exception:
                result = None
            self._emitter.downloadsFetched.emit(result)

        self._dl_fetch_thread = threading.Thread(target=_work, daemon=True, name="marketplace-downloads")
        self._dl_fetch_thread.start()
        self._dl_worker = self._dl_fetch_thread

    def _sync_download_counts(self, counts: dict) -> None:
        for plugin in self._all_plugins or []:
            name = plugin.get("name")
            if name in counts:
                if counts[name] is None:
                    plugin.pop("downloads", None)
                else:
                    plugin["downloads"] = counts[name]

    def _on_downloads_fetched(self, result) -> None:
        self._dl_fetch_thread = None
        self._dl_worker = None
        names = list(getattr(self, "_dl_fetch_pending", []) or [])
        self._dl_fetch_pending = []
        if not result:
            if names:
                self._schedule_downloads_fetch(list(self._all_plugins or []))
            return

        changed = False
        plugin_by_name = {}
        for p in self._all_plugins or []:
            plugin_by_name[p.get("name", "")] = p
        for name, count in result.items():
            p = plugin_by_name.get(name)
            if p is not None and not p.get("downloads") and count:
                p["downloads"] = count
                changed = True
        if changed:
            self._sync_download_counts(
                {name: plugin_by_name[name].get("downloads") for name in result if name in plugin_by_name}
            )
            self._render_plugins(self._all_plugins or [])

    # ── 任务队列 ────────────────────────────────────────────

    @staticmethod
    def _wrapped_task_fn(fn: Callable[[], bool]) -> Callable[[], bool]:
        """包装任务函数：执行后在后台线程预热插件状态缓存"""

        def _run():
            ok = fn()
            try:
                get_installer().get_installed_map()
                get_installer().get_status_map()
            except Exception:
                pass
            return ok

        return _run

    def _task_for(self, name: str) -> Optional[dict]:
        task = self._active_tasks.get(name)
        if task is not None:
            return task
        for t in self._task_queue:
            if t.get("name") == name:
                return t
        return None

    def _is_plugin_task_active(self, name: str) -> bool:
        if name in self._active_tasks:
            return True
        return any(t.get("name") == name for t in self._task_queue)

    def _is_queued(self, task: Optional[dict]) -> bool:
        """任务是否仍在排队（未开始执行）。按对象身份比较，避免同内容 dict 误判。"""
        return task is not None and any(t is task for t in self._task_queue)

    def _is_cancellable(self, task: Optional[dict]) -> bool:
        if not task:
            return False
        if self._is_queued(task):
            # 排队中直接出队即可，任何类型（含卸载）都能取消
            return True
        token = task.get("token")
        if token is None or not task.get("cancellable"):
            return False
        return not token.is_sealed and not token.cancelled

    def _submit_task(
        self,
        *,
        kind: str,
        name: str,
        fn: Callable[[], bool],
        busy_text: str,
        status_text: str = "",
        status_color: str = "",
        meta: Optional[dict] = None,
        keep_disabled: bool = False,
        reload_ui: bool = False,
        manages_restore: bool = False,
        batch: bool = False,
    ) -> None:
        task = {
            "manages_restore": manages_restore,
            "kind": kind,
            "name": name,
            "fn": self._wrapped_task_fn(fn),
            "busy_text": busy_text,
            "status_text": status_text,
            "status_color": status_color,
            "meta": meta,
            "keep_disabled": keep_disabled,
            "reload_ui": reload_ui,
            "batch": bool(batch),
            "token": _cancel.CancelToken() if kind in ("install", "update") else None,
            "cancellable": False,
            "progress": None,
            "progress_text": "",
        }
        self._task_queue.append(task)
        self._try_start_next()
        self.changed.emit()

    @staticmethod
    def _task_bucket(task: dict) -> str:
        """调度优先级分桶：本地操作 > 手动下载 > 批量更新。"""
        if task.get("kind") in _LOCAL_TASK_KINDS:
            return "local"
        return "batch" if task.get("batch") else "manual"

    def _pick_next_task(self) -> Optional[int]:
        """按桶优先级取下一个可启动任务的下标；返回 None 表示没有可启动的。"""
        active_local = sum(1 for t in self._active_tasks.values() if t.get("kind") in _LOCAL_TASK_KINDS)
        active_download = len(self._active_tasks) - active_local
        for bucket in ("local", "manual", "batch"):
            if bucket == "local" and active_local >= _MAX_CONCURRENT_LOCAL_TASKS:
                continue
            if bucket != "local" and active_download >= _MAX_CONCURRENT_TASKS:
                continue
            for i, task in enumerate(self._task_queue):
                if self._task_bucket(task) != bucket:
                    continue
                if task.get("name", "") in self._active_tasks:
                    continue
                return i
        return None

    def _try_start_next(self) -> None:
        while self._task_queue:
            idx = self._pick_next_task()
            if idx is None:
                break
            self._start_task(self._task_queue.pop(idx))
        self._task_active = bool(self._active_tasks)
        self._active_task = next(iter(self._active_tasks.values()), None)

    def _start_task(self, task: dict) -> None:
        name = task["name"]
        self._task_active = True
        self._active_task = task
        self._active_tasks[name] = task
        # 出队即进行中：推一帧让前端从「排队中…」切回实际阶段文案
        self.progress.emit(self._task_progress_payload(task))

        def _work():
            token = task.get("token")
            try:
                if token is not None:
                    with _cancel.bind(token, lambda frac, txt, t=task: self._emitter.taskProgress.emit(t, frac, txt)):
                        result = task["fn"]()
                else:
                    result = task["fn"]()
                self._emitter.taskDone.emit(task, bool(result))
            except _cancel.InstallCancelled:
                self._emitter.taskFailed.emit(task, f"{_CANCELLED_MARK}已取消")
            except Exception as e:  # noqa: BLE001
                self._emitter.taskFailed.emit(task, f"{e}\n{traceback.format_exc()}")

        th = threading.Thread(target=_work, daemon=True, name=f"marketplace-{task['kind']}-{name}")
        task["thread"] = th
        self._worker_thread = th
        th.start()

    def _task_progress_payload(self, task: dict) -> dict:
        name = task.get("name", "")
        return {
            "name": name,
            "progress": task.get("progress"),
            "progress_text": task.get("progress_text", ""),
            "busy_text": task.get("busy_text", ""),
            "cancellable": self._is_cancellable(task),
            "queued": self._is_queued(task),
        }

    def _on_task_progress(self, task: dict, fraction, text: str) -> None:
        if task.get("kind") not in ("install", "update"):
            return
        task["progress"] = fraction
        if text:
            task["progress_text"] = text
        self.progress.emit(self._task_progress_payload(task))

    def _mark_cancellable(self, name: str) -> None:
        task = self._task_for(name)
        if task is not None and task.get("token") is not None:
            task["cancellable"] = True
            self.progress.emit(self._task_progress_payload(task))
            self.changed.emit()

    def _cancel_task(self, name: str) -> bool:
        for i, task in enumerate(list(self._task_queue)):
            if task.get("name") == name:
                self._task_queue.pop(i)
                token = task.get("token")
                if token is not None:
                    token.cancel()
                self.changed.emit()
                self.toast.emit({"text": f"{name} 已取消", "tone": "warn"})
                return True
        task = self._active_tasks.get(name)
        if task is None:
            return False
        token = task.get("token")
        if token is None:
            return False
        if token.is_sealed:
            self.toast.emit({"text": f"{name} 正在落位或安装依赖，无法取消", "tone": "warn"})
            return False
        if not token.cancel():
            # 与 seal 竞态：取消没置位成功，不能切「取消中…」
            if token.is_sealed:
                self.toast.emit({"text": f"{name} 正在落位或安装依赖，无法取消", "tone": "warn"})
                return False
            return True
        task["cancellable"] = False
        task["busy_text"] = "取消中…"
        task["progress_text"] = ""
        self.progress.emit(self._task_progress_payload(task))
        self.changed.emit()
        return True

    def _on_task_done(self, task: dict, success: bool) -> None:
        kind, name = task["kind"], task["name"]
        if self._active_tasks.get(name) is task:
            self._active_tasks.pop(name, None)
            self._active_task = next(iter(self._active_tasks.values()), None)
            self._task_active = bool(self._active_tasks)
        self._record_task_result(task, success)
        if kind == "install":
            self._on_install_done(name, success)
        elif kind == "update":
            self._on_update_done(task, success)
        else:
            self._on_manage_done(task, success)
        self._try_start_next()
        self.changed.emit()

    def _on_task_error(self, task: dict, err: str) -> None:
        kind, name = task["kind"], task["name"]
        if err.startswith(_CANCELLED_MARK):
            if self._active_tasks.get(name) is task:
                self._active_tasks.pop(name, None)
                self._active_task = next(iter(self._active_tasks.values()), None)
                self._task_active = bool(self._active_tasks)
            if kind == "update" and not task.get("superseded"):
                was_disabled = task.get("keep_disabled", False)
                if not was_disabled:
                    self._reload_plugin_ui_on_gui(name)
            if not task.get("superseded"):
                self.toast.emit({"text": f"{name} 已取消", "tone": "warn"})
            self._try_start_next()
            self.changed.emit()
            return
        if self._active_tasks.get(name) is task:
            self._active_tasks.pop(name, None)
            self._active_task = next(iter(self._active_tasks.values()), None)
            self._task_active = bool(self._active_tasks)
        self._record_task_result(task, False, err)
        if kind == "install":
            self._on_install_error(name, err)
        elif kind == "update":
            self._on_update_error(name, err)
        else:
            action = {"enable": "启用", "disable": "禁用", "uninstall": "卸载"}[kind]
            self._on_manage_error(name, action, err)
        self._try_start_next()
        self.changed.emit()

    def _record_task_result(self, task: dict, success: bool, err: str = "") -> None:
        kind = task.get("kind")
        if kind not in ("install", "update"):
            return
        name = task.get("name", "")
        if not name:
            return
        error = ""
        if not success:
            error = (err or get_installer().last_error or "操作失败")[:500]
        try:
            get_records().add(kind, name, success, error=error, meta=task.get("meta"))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Marketplace] 记录下载/更新结果失败: {e}")
        self.changed.emit()

    # ── 安装 / 更新 / 启停 / 卸载 ──────────────────────────

    def _find_plugin(self, name: str) -> Optional[dict]:
        for src in (self._all_plugins, self._plugin_data):
            for p in src or []:
                if p.get("name") == name:
                    return p
        for p in self._build_local_extra_plugins():
            if p.get("name") == name:
                return p
        return None

    @staticmethod
    def _review_key(meta: dict) -> str:
        # 同名同版本仍可能切换源、分支、平台包或能力声明。页面状态不参与身份比较。
        fields = (
            "name",
            "version",
            "type",
            "api_version",
            "capabilities",
            "manifest",
            "source",
            "tarball",
            "_marketplace",
            "_marketplace_source",
            "dependencies",
            "service_process",
            "ui_process",
            "ui_worker",
        )
        return json.dumps({k: meta[k] for k in fields if k in meta}, sort_keys=True, separators=(",", ":"))

    def _review_manifest_for(self, name: str, meta: dict, manifest: dict) -> Optional[dict]:
        """审查用清单：条目自带 capabilities 键 → 直接用（列表=已声明，null=已知未声明，
        新市场索引发这两种，不必远端拉取）；否则远端缓存 → 本地已装同版本；都没有返回 None"""
        if "capabilities" in manifest:
            if manifest is meta and manifest["capabilities"] is None:
                # 市场索引用 null 标注「缺省」。真实 plugin.json 显式 null 则是格式错误。
                return {k: v for k, v in manifest.items() if k != "capabilities"}
            return manifest
        cached = self._review_manifest_cache.get(self._review_key(meta))
        if cached is not None:
            return cached
        try:
            local = get_installer().get_manifest_map().get(name)
        except Exception:  # noqa: BLE001
            local = None
        if (
            isinstance(local, dict)
            and isinstance(local.get("capabilities"), list)
            and str(local.get("version") or "") == str(meta.get("version") or "")
        ):
            return local
        return None

    @staticmethod
    def _grant_target(name):
        from drifox_zero.plugin_deps import PLUGIN_NAME_RE

        if not PLUGIN_NAME_RE.fullmatch(name) or ".." in name:
            return None
        installer = get_installer()
        for attr in ("_plugins_dir", "_disabled_dir"):
            if (root := getattr(installer, attr, None)) is None:
                continue
            path = root / name
            if not path.is_symlink() and path.is_dir() and grants.record_path(path).is_file():
                return path
        return None

    @classmethod
    def _installed_grant(cls, name):
        if (path := cls._grant_target(name)) is not None:
            manifest = get_installer()._read_manifest_at(path)
            if isinstance(manifest, dict) and manifest.get("name", name) == name:
                return path, manifest
        return None

    def review_local(self, name):
        selected = self._installed_grant(name)
        if not selected or self._is_plugin_task_active(name):
            return {"ok": False, "message": "没有可复核的本地清单或插件正在更新"}
        path, manifest = selected
        issue = grants.permissions.grant_issue(path, name, manifest)
        self._local_reviews[name] = selected
        self._review_targets.pop(name, None)
        self._pending_reviews.pop(name, None)
        self._auto_installs.pop(name, None)
        self._review_operations[name] = "local"
        self._review_plans[name] = []
        review = grants.summarize(manifest)
        review["summary"].insert(0, issue or "重新确认当前清单。已移除的权限不会继续保留。")
        return {"ok": True, "review_required": True, "review": self._build_review(name, review)}

    def install(self, name: str) -> dict:
        if self._is_plugin_task_active(name):
            return {"ok": False, "message": "该插件正在安装或更新中"}
        return self._request_review(name, "install")

    def _request_review(self, name, operation):
        meta = self._find_plugin(name)
        if meta is None:
            return {"ok": False, "message": "插件不存在"}
        if self._pending_reviews.get(name):
            if (
                self._auto_installs.get(name) == self._review_key(meta)
                and self._review_targets.get(name) == self._review_key(meta)
            ):
                return {"ok": True, "auto_installing": True}
            self._auto_installs.pop(name, None)
            return {
                "ok": True,
                "review_required": True,
                "review_pending": True,
                "review": {**_pending_permission_review(), "operation": operation},
            }
        # 市场条目自报的 type 不能证明它是宿主内置插件。
        self._permission_reviews.pop(name, None)
        self._local_reviews.pop(name, None)
        self._review_targets[name] = self._review_key(meta)
        self._review_operations[name] = operation
        self._review_plans[name] = []
        dependencies = meta.get("dependencies")
        if operation == "install" and isinstance(dependencies, dict) and dependencies.get("plugins"):
            plan, missing = get_installer().resolve_plugin_deps(meta, find_meta=self._find_plugin, use_cache=True)
            if missing:
                return {"ok": False, "message": "找不到前置插件 " + "、".join(missing)}
            self._review_plans[name] = deepcopy(plan)
        if operation == "install":
            items = [meta, *self._review_plans[name]]
            # 目标与全部待装前置均已明确零能力 → 不拉取、不弹窗，直接入队安装。
            if all(self._can_skip_review(item) for item in items):
                return self._auto_install_now(name)
            # 目标自身已知要请求权限 → 直接弹确认窗（前置清单仍在其中继续加载）。
            # 否则（目标零能力或清单尚未知）先静默核实后台清单：全部到齐且零能力就直接装，
            # 届时才确认需要权限再发 install_review 弹窗，避免先弹「正在读取插件清单…」白走一趟。
            target_needs_review = self._preview_manifest(meta) is not None and not self._can_skip_review(meta)
            pending = set()
            for item in items:
                if self._preview_manifest(item) is None and self._start_review_manifest_fetch(item["name"], item):
                    pending.add(self._review_key(item))
            if pending:
                self._pending_reviews[name] = pending
                silent = not target_needs_review
                if silent:
                    self._auto_installs[name] = self._review_key(meta)
                else:
                    self._auto_installs.pop(name, None)
                return {
                    "ok": True,
                    "review_required": not silent,
                    "review_pending": True,
                    "review": {**_pending_permission_review(), "operation": operation},
                }
        # 旧索引可能只给出前置插件名称，或后台拉不到 → 弹窗展示已知信息。
        pending = set()
        for item in [meta, *self._review_plans[name]]:
            if self._preview_manifest(item) is None and self._start_review_manifest_fetch(item["name"], item):
                pending.add(self._review_key(item))
        if pending:
            self._pending_reviews[name] = pending
            return {
                "ok": True,
                "review_required": True,
                "review_pending": True,
                "review": {**_pending_permission_review(), "operation": operation},
            }
        self._auto_installs.pop(name, None)
        return {"ok": True, "review_required": True, "review": self._build_review(name, self._preview(meta))}

    def _can_skip_review(self, meta: dict) -> bool:
        """索引已知清单且明确无能力请求（或 api_version>=2 省略字段，运行时同样按空清单处理）。"""
        manifest = self._preview_manifest(meta)
        if not isinstance(manifest, dict):
            return False
        processes = (manifest.get("service_process"), manifest.get("ui_worker"))
        if any(isinstance(item, dict) and "stdio" in item for item in processes):
            return False
        caps = manifest.get("capabilities")
        if isinstance(caps, list):
            return len(caps) == 0
        version = manifest.get("api_version")
        return isinstance(version, int) and version >= 2

    def _auto_install_now(self, name: str) -> dict:
        meta = self._find_plugin(name)
        if meta is None:
            return {"ok": False, "message": "插件不存在"}
        target_key = self._review_key(meta)
        if self._review_targets.get(name) != target_key:
            return {"ok": False, "message": "权限审查已过期，请重新发起安装"}
        # 用与弹窗确认完全相同的下载前/落位前上限校验入队，但不保留可确认的票据。
        review = self._build_review(name, self._preview(meta))
        self._permission_reviews.pop(name, None)
        self._review_operations.pop(name, None)
        plan = self._review_plans.pop(name, [])
        self._review_targets.pop(name, None)
        self._async_install(deepcopy(meta), review=review, plan=plan)
        return {"ok": True}

    def _preview_manifest(self, meta):
        manifest = meta.get("manifest") if isinstance(meta.get("manifest"), dict) else meta
        return self._review_manifest_for(meta["name"], meta, manifest)

    def _preview(self, meta):
        manifest = self._preview_manifest(meta)
        return grants.summarize(manifest) if manifest is not None else _unknown_permission_review()

    @classmethod
    def _update_changes(cls, name, local, manifest, current):
        # 本地文件可能已被开发工具修改。它不能替代安装时用户确认的授权记录。
        changes = set(grants.additions(grants.summarize(local), current))
        if manifest is not None and (target := cls._grant_target(name)) is not None:
            changes.update(grants.permissions.grant_changes(target, name, manifest))
        return sorted(changes)

    def _build_review(self, name, review):
        review["operation"] = self._review_operations[name]
        review["ticket"] = secrets.token_hex(16)
        if review["operation"] == "update":
            local = get_installer().get_manifest_map().get(name)
            if local:
                manifest = self._preview_manifest(self._find_plugin(name))
                review["added"] = self._update_changes(name, local, manifest, review)
                review["previous_version"] = local.get("version")
        dependencies = []
        for meta in self._review_plans[name]:
            item = self._preview(meta)
            dependencies.append({"name": meta["name"], "version": meta.get("version"), **item})
        review["dependencies"] = dependencies
        self._permission_reviews[name] = deepcopy(review)
        return review

    def _start_review_manifest_fetch(self, name: str, meta: dict) -> bool:
        """后台拉远端清单；True=在拉/将推 install_review 事件，False=拉不到"""
        key = self._review_key(meta)
        if key in self._review_fetching:
            return True
        if key in self._review_manifest_failed:
            return False
        urls = review_manifest_urls(meta)
        if not urls:
            self._review_manifest_failed.add(key)
            return False
        self._review_fetching.add(key)

        def _work():
            manifest = None
            err = ""
            for url in urls:
                try:
                    mgr = get_marketplace_manager()
                    resp = mgr._http_get(url, timeout=8, follow_redirects=True)
                    data = resp.json()
                except Exception as e:  # noqa: BLE001
                    err = str(e)
                    continue
                if isinstance(data, dict):
                    manifest = data
                    err = ""
                    break
            self._emitter.reviewFetched.emit(key, name, manifest, err)

        threading.Thread(target=_work, daemon=True, name=f"marketplace-review-{name}").start()
        return True

    def _on_review_fetched(self, key: str, name: str, manifest, err: str) -> None:
        self._review_fetching.discard(key)
        waiting = [owner for owner, keys in self._pending_reviews.items() if key in keys]
        batch = self._update_batch
        for_batch = batch is not None and key in batch.pending
        if not waiting and not for_batch:
            return
        if isinstance(manifest, dict):
            self._review_manifest_cache[key] = manifest
        else:
            self._review_manifest_failed.add(key)
            logger.warning(f"[Marketplace] 读取插件清单失败（{name}）: {err}")
        if for_batch:
            batch.pending.remove(key)
            if not batch.pending:
                self.install_review.emit({"name": "", "review": self._batch_review(batch)})
        for owner in waiting:
            pending = self._pending_reviews[owner]
            pending.discard(key)
            if pending:
                continue
            self._pending_reviews.pop(owner)
            auto_key = self._auto_installs.pop(owner, None)
            meta = self._find_plugin(owner)
            if meta is None or self._review_key(meta) != self._review_targets.get(owner):
                self._permission_reviews.pop(owner, None)
                self._review_targets.pop(owner, None)
                self._review_plans.pop(owner, None)
                self._review_operations.pop(owner, None)
                continue
            if (
                auto_key is not None
                and auto_key == self._review_key(meta)
                and all(self._can_skip_review(m) for m in [meta, *self._review_plans.get(owner, [])])
            ):
                self._auto_install_now(owner)
                continue
            review = self._build_review(owner, self._preview(meta))
            payload = {"name": owner, "review": review}
            if auto_key is not None:
                payload["silent"] = True
            self.install_review.emit(payload)

    def confirm_install(self, name: str, ticket: str | None = None) -> dict:
        """用户确认权限审查后才进入实际安装队列。"""
        review = self._permission_reviews.get(name)
        if not review or (ticket is not None and review["ticket"] != ticket):
            return {"ok": False, "message": "权限审查已过期，请重新打开"}
        self._permission_reviews.pop(name)
        if review["operation"] == "local":
            previous = self._local_reviews.pop(name, None)
            if review.get("invalid_stdio"):
                return {"ok": False, "message": "请先修复外部运行时或入口声明"}
            if not previous or self._installed_grant(name) != previous or self._is_plugin_task_active(name):
                return {"ok": False, "message": "本地清单已改变，请重新审查"}
            path, manifest = previous
            grants.record_grants(path, manifest)
            if path.parent == get_installer()._plugins_dir and self._status_map.get(name) != "disabled":
                from .installer import plugin_control

                plugin_control()["reload"](name, action="updated", wait=False)
            self.toast.emit({"text": f"{name} 的本地权限已确认", "tone": "ok"})
            return {"ok": True, "confirmed": True}
        meta = self._find_plugin(name)
        target = self._review_targets.pop(name, None)
        if meta is None or review is None or target != self._review_key(meta):
            return {"ok": False, "message": "权限审查已过期，请重新发起安装"}
        plan = self._review_plans.pop(name, [])
        operation = self._review_operations.pop(name, None)
        for dep in plan:
            current = self._find_plugin(dep["name"])
            if not current or self._review_key(current) != self._review_key(dep):
                return {"ok": False, "message": "前置插件已改变，请重新审查"}
        if operation == "update":
            self._async_update(deepcopy(meta), review=review)
        else:
            self._async_install(deepcopy(meta), review=review, plan=plan)
        return {"ok": True, "confirmed": True}

    def _async_install(self, plugin_meta: dict, *, review: dict | None = None, plan=()) -> None:
        name = plugin_meta.get("name", "")

        def install():
            installer = get_installer()
            if review is None:
                return installer.install_with_dependencies(plugin_meta)

            pinned = {dep["name"]: dep for dep in plan}
            checks = {dep["name"]: grants.verifier(dep["name"], dep) for dep in review["dependencies"]}
            return installer.install_with_dependencies(
                plugin_meta,
                find_meta=pinned.get,
                verify_manifest=grants.verifier(name, review),
                dependency_checks=checks,
            )

        self._submit_task(
            kind="install",
            name=name,
            fn=install,
            busy_text="安装中…",
            status_text="安装中…",
            status_color=_text_color(secondary=True),
            meta=plugin_meta,
        )
        self._mark_cancellable(name)

    def _on_install_done(self, name: str, success: bool) -> None:
        if success:
            self._refresh_row_states()
            self.toast.emit({"text": f"{name} 安装成功", "tone": "ok"})
        else:
            self._refresh_row_states()
            err = get_installer().last_error or ""
            if f"{name} 的下载清单" in err:
                self.toast.emit(
                    {"text": f"{name} 下载清单与审查不符，已停止安装。请刷新市场后重新审查", "tone": "danger"}
                )
            elif self._is_git_missing(err):
                self.toast.emit({"text": f"{name} 安装失败：未检测到 git，已为你引导安装", "tone": "danger"})
                self._guide_install_git(name)
            else:
                self.toast.emit({"text": f"{name} 安装失败：请检查网络或插件源", "tone": "danger"})

    def _is_git_missing(self, err: str) -> bool:
        return "未检测到 git" in (err or "")

    _GIT_INSTALL_HINTS = {
        "win32": (
            "winget install --id Git.Git -e --source winget（Windows 11/10 现代版自带 winget；"
            "若无 winget，去 https://git-scm.com/download/win 下载安装包）"
        ),
        "darwin": (
            "brew install git（已装 Homebrew 时首选）；未装 Homebrew 则执行 "
            "xcode-select --install 装 Xcode 命令行工具（自带 git）"
        ),
        "linux": (
            "按发行版选一条：Debian/Ubuntu → sudo apt install -y git；"
            "Fedora/RHEL → sudo dnf install -y git；Arch → sudo pacman -S git"
        ),
    }

    def _build_git_install_prompt(self, plugin_name: str) -> str:
        system = sys.platform
        if system.startswith("linux"):
            system = "linux"
        hint = self._GIT_INSTALL_HINTS.get(system, "请到 https://git-scm.com/downloads 下载对应系统的安装包")
        os_label = {"win32": "Windows", "darwin": "macOS", "linux": "Linux"}.get(system, system)
        return (
            f"我装插件「{plugin_name}」失败，原因是本机没有 git（不在 PATH）。\n"
            f"当前系统：{os_label}。\n"
            f"请帮我用这条命令安装 git：{hint}\n"
            f"装完后执行 `git --version` 确认可用，再告诉我，我会重新尝试安装插件。\n"
            f"注意：装完 git 可能需要重启 DriFox 才能被 PATH 识别。"
        )

    def _guide_install_git(self, plugin_name: str = "") -> None:
        try:
            if ui_registry is not None:
                ui_registry.hide_floating_card_globally("plugin-marketplace")
            from drifox_zero.sdk import caps_for

            writer = caps_for("input.write")
            if writer is None:
                logger.warning("[Marketplace] 无 input.write 能力，git 缺失引导跳过")
                return
            writer(self._build_git_install_prompt(plugin_name))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Marketplace] git 缺失引导失败（忽略）: {e}")

    def _on_install_error(self, name: str, err: str) -> None:
        self._refresh_row_states()
        msg = err
        m = re.search(r"Command\s*'\[.*?\]'\s*returned.*", err)
        if m:
            msg = m.group(0)[:120]
        elif len(err) > 120:
            msg = err[:120] + "..."
        self.toast.emit({"text": f"{name} 安装失败：{msg}", "tone": "danger"})

    def update(self, name: str) -> dict:
        meta = self._find_plugin(name)
        if meta is None:
            return {"ok": False, "message": "插件不存在"}
        local = get_installer().get_manifest_map().get(name)
        manifest = meta.get("manifest") if isinstance(meta.get("manifest"), dict) else meta
        declared = self._review_manifest_for(name, meta, manifest)
        if not local or declared is None or self._update_changes(name, local, declared, grants.summarize(declared)):
            return self._request_review(name, "update")
        self._async_update(deepcopy(meta))
        return {"ok": True}

    def _async_update(self, plugin_meta: dict, *, review=None, batch: bool = False) -> None:
        name = plugin_meta.get("name", "")
        was_disabled = (self._status_map or {}).get(name) in ("disabled", "builtin_disabled")

        def update():
            from .installer import _before_replace, _verify_download
            from .marketplace_manager import _unload_plugin_ui_on_main

            verify = grants.verifier(name, review) if review is not None else None
            before = None if was_disabled else _unload_plugin_ui_on_main
            with _verify_download.set(verify), _before_replace.set(before):
                return get_installer().update(plugin_meta)

        self._submit_task(
            kind="update",
            name=name,
            fn=update,
            manages_restore=True,
            busy_text="下载中…",
            status_text="更新中…",
            status_color="#FFA726",
            meta=plugin_meta,
            keep_disabled=was_disabled,
            batch=batch,
        )
        self._mark_cancellable(name)

    def _on_update_done(self, task: dict, success: bool) -> None:
        name = task["name"]
        keep_disabled = task.get("keep_disabled", False)
        if success:
            if not keep_disabled:
                self._reload_plugin_ui_on_gui(name)
            self._refresh_row_states()
            self.toast.emit({"text": f"{name} 更新成功", "tone": "ok"})
        else:
            if not keep_disabled and not task.get("manages_restore"):
                self._reload_plugin_ui_on_gui(name)
            self._refresh_row_states()
            err = get_installer().last_error or ""
            message = err if "下载清单" in err else f"{name} 更新失败，已保留旧版"
            self.toast.emit({"text": message, "tone": "danger"})

    def _on_update_error(self, name: str, err: str) -> None:
        self._refresh_row_states()
        msg = err
        m = re.search(r"Command\s*'\[.*?\]'\s*returned.*", err)
        if m:
            msg = m.group(0)[:120]
        elif len(err) > 120:
            msg = err[:120] + "..."
        self.toast.emit({"text": f"{name} 更新失败：{msg}", "tone": "danger"})

    def enable(self, name: str) -> dict:
        meta = self._find_plugin(name)
        if meta is None:
            return {"ok": False, "message": "插件不存在"}
        self._async_enable(meta)
        return {"ok": True}

    def disable(self, name: str) -> dict:
        meta = self._find_plugin(name)
        if meta is None:
            return {"ok": False, "message": "插件不存在"}
        self._async_disable(meta)
        return {"ok": True}

    def uninstall(self, name: str) -> dict:
        meta = self._find_plugin(name)
        if meta is None:
            return {"ok": False, "message": "插件不存在"}
        # 同插件还在下载/更新：能取消就先取消（随后卸载立刻接上）；已封盘落位的等它自行结束
        self._cancel_download_for_uninstall(name)
        self._async_uninstall(meta)
        return {"ok": True}

    def _cancel_download_for_uninstall(self, name: str) -> None:
        """卸载前清掉同插件的下载/更新任务：排队中的直接出队，运行中的置取消位。"""
        for i in range(len(self._task_queue) - 1, -1, -1):
            task = self._task_queue[i]
            if task.get("name") == name and task.get("kind") in ("install", "update"):
                self._task_queue.pop(i)
                token = task.get("token")
                if token is not None:
                    token.cancel()
        task = self._active_tasks.get(name)
        if task is None or task.get("kind") not in ("install", "update"):
            return
        token = task.get("token")
        if token is None or token.is_sealed:
            return
        # 取消是被卸载取代的：取消回调不再把旧版 UI 重新加载回来
        task["superseded"] = True
        if token.cancel():
            task["cancellable"] = False
            task["busy_text"] = "取消中…"
            task["progress_text"] = ""
            self.progress.emit(self._task_progress_payload(task))

    def _reload_plugin_ui_on_gui(self, name: str) -> None:
        try:
            from .installer import plugin_control

            pm = extensions_manager()
            pm.rescan_plugin(name)
            plugin = pm.get_plugin(name)
            if plugin is not None and plugin.has_component("ui"):
                plugin_control()["reload_ui"](name)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[Marketplace] 更新后重载插件 UI({name}) 失败（忽略）: {e}")

    def _reload_plugin_components_on_gui(self, name: str, enabled: bool) -> None:
        try:
            from drifox_zero.sdk import caps_for

            reload_components = caps_for("plugin.reload_components")
            if reload_components is None:
                logger.warning(
                    f"[Marketplace] plugin.reload_components 能力不可用，跳过全组件补载 ({name}, enabled={enabled})"
                )
                return
            reload_components(name, enabled)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Marketplace] 全组件补载失败 ({name}, enabled={enabled}): {e}")

    def _unload_plugin_ui_on_start(self, name: str) -> None:
        """任务真正开始执行时再在主线程卸载插件 UI（排队期间界面保持不动）。

        旧实现提交任务时就在 GUI 线程同步卸载：任务排在下载队列后面时用户会看到
        插件界面先消失、卡片长时间停在「卸载中…」但目录还在。改为 worker 开始时
        经 plugin.control.unload_ui 投递主线程卸载（与安装/更新同一通道）。
        主线程未确认卸载完成时中止，避免目录删除后旧 QWidget 悬空。
        """
        from .installer import plugin_control

        if not plugin_control()["unload_ui"](name, timeout=10.0):
            raise RuntimeError(f"{name} 界面未完成卸载，操作已中止")

    def _async_enable(self, plugin_meta: dict) -> None:
        name = plugin_meta.get("name", "")
        was_builtin = (self._status_map or {}).get(name) == "builtin_disabled"
        self._submit_task(
            kind="enable",
            name=name,
            fn=lambda n=name: get_installer().enable(n),
            busy_text="启用中…",
            status_text="启用中…",
            status_color="#4CAF50",
            reload_ui=was_builtin,
        )

    def _async_disable(self, plugin_meta: dict) -> None:
        name = plugin_meta.get("name", "")
        was_builtin = (self._status_map or {}).get(name) == "builtin_enabled"

        def disable():
            self._unload_plugin_ui_on_start(name)
            return get_installer().disable(name)

        self._submit_task(
            kind="disable",
            name=name,
            fn=disable,
            busy_text="禁用中…",
            status_text="禁用中…",
            status_color="#FF9800",
            reload_ui=was_builtin,
        )

    def _async_uninstall(self, plugin_meta: dict) -> None:
        name = plugin_meta.get("name", "")

        def uninstall():
            self._unload_plugin_ui_on_start(name)
            return get_installer().uninstall(name)

        self._submit_task(
            kind="uninstall",
            name=name,
            fn=uninstall,
            busy_text="卸载中…",
            status_text="卸载中…",
            status_color="#F44336",
        )

    def _on_manage_done(self, task: dict, success: bool) -> None:
        name = task["name"]
        kind = task["kind"]
        action = {"enable": "启用", "disable": "禁用", "uninstall": "卸载"}[kind]
        if success:
            if kind in ("enable", "disable") and task.get("reload_ui"):
                self._reload_plugin_components_on_gui(name, enabled=(kind == "enable"))
            if kind in ("enable", "disable") and ui_registry is not None:
                try:
                    ui_registry.refresh_sidebar_launcher()
                except Exception as e:  # noqa: BLE001
                    logger.debug(f"[Marketplace] 刷新侧栏启动器失败（忽略）: {e}")
            self._refresh_row_states()
            self.toast.emit({"text": f"{name} {action}成功", "tone": "ok"})
        else:
            self._refresh_row_states()
            self.toast.emit({"text": f"{name} {action}失败", "tone": "danger"})

    def _on_manage_error(self, name: str, action: str, err: str) -> None:
        self._refresh_row_states()
        self.toast.emit({"text": f"{name} {action}失败：{str(err)[:120]}", "tone": "danger"})

    def _update_candidates(self) -> dict[str, dict]:
        candidates = {}
        for meta in self._all_plugins or []:
            name = meta.get("name", "")
            if name in self._installed_set and self._has_update(meta, True) and not self._is_plugin_task_active(name):
                candidates.setdefault(name, meta)
        return candidates

    def update_all(self) -> dict:
        self._update_batch = None
        targets = self._update_candidates()
        if not targets:
            return {"ok": False, "message": "没有待更新的插件"}
        local = get_installer().get_manifest_map()
        batch = _UpdateBatch(deepcopy(targets), {n: deepcopy(local[n]) for n in targets if local.get(n)})
        self._update_batch = batch
        for name, meta in batch.targets.items():
            if name in batch.local and self._preview_manifest(meta) is None:
                key = self._review_key(meta)
                self._review_manifest_failed.discard(key)
                if self._start_review_manifest_fetch(name, meta):
                    batch.pending.add(key)
        review = self._batch_review(batch)
        if not batch.pending and not review["changes"] and not review["skipped"]:
            return self.confirm_update_all(batch.ticket)
        return {"ok": True, "review_required": True, "review_pending": bool(batch.pending), "review": review}

    def _batch_review(self, batch: _UpdateBatch) -> dict:
        result = {"operation": "update_all", "ticket": batch.ticket, "total": len(batch.targets)}
        if batch.pending:
            return {**result, "pending": True}
        changes, skipped = [], []
        for name, meta in batch.targets.items():
            local = batch.local.get(name)
            manifest = self._preview_manifest(meta)
            if not local or manifest is None:
                skipped.append(name)
                continue
            current = grants.summarize(manifest)
            added = self._update_changes(name, local, manifest, current)
            batch.checks[name] = current if added else None
            if added:
                changes.append({
                    "name": name, "previous_version": local.get("version"), "version": meta.get("version"),
                    "added": added, "required": [i for i in current["required"] if i["id"] in added],
                })
        return {**result, "changes": changes, "skipped": skipped, "total": len(batch.checks)}

    def confirm_update_all(self, ticket: str, cancel: bool = False) -> dict:
        batch = self._update_batch
        expired = {"ok": False, "message": "更新清单已变化，请重新点击全部更新"}
        if not batch or batch.ticket != ticket:
            return expired
        if cancel:
            self._update_batch = None
            return {"ok": True}
        if batch.pending:
            return {"ok": False, "message": "正在读取插件清单"}
        self._update_batch = None
        if not batch.checks:
            return {"ok": False, "message": "未能核实插件权限，请稍后重试"}
        # 整批复核完成后才允许首个任务入队，不能部分使用过期的审查结果。
        candidates = self._update_candidates()
        local = get_installer().get_manifest_map()
        for name in batch.checks:
            if (name not in candidates or local.get(name) != batch.local[name]
                    or self._review_key(candidates[name]) != self._review_key(batch.targets[name])):
                return expired
        for name, check in batch.checks.items():
            self._async_update(batch.targets[name], review=check, batch=True)
        return {"ok": True, "message": f"已加入更新队列：{len(batch.checks)} 个插件"}

    def cancel(self, name: str) -> dict:
        ok = self._cancel_task(name)
        return {"ok": ok}

    # ── 行状态刷新 ──────────────────────────────────────────

    def _refresh_row_states(self) -> None:
        if self._rs_running:
            self._rs_pending = True
            return
        self._rs_running = True
        all_plugins = list(self._all_plugins)
        market_names = frozenset(p.get("name", "") for p in all_plugins)

        def _work():
            try:
                inst = get_installer()
                inst_map = inst.get_installed_map()
                status_map = inst.get_status_map()
                extras = self._build_local_extra_plugins_bg(status_map, market_names, inst_map)
                self._emitter.statesScanned.emit((inst_map, status_map, extras))
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[Marketplace] 行状态扫描失败: {e}")
                self._emitter.statesScanned.emit(None)

        self._rs_fetch_thread = threading.Thread(target=_work, daemon=True, name="marketplace-states")
        self._rs_worker = None
        self._rs_fetch_thread.start()

    def _on_row_states_scanned(self, result) -> None:
        self._rs_running = False
        if self._rs_pending:
            self._rs_pending = False
            self._refresh_row_states()
            return
        if result is None:
            return
        inst_map, status_map, extras = result
        self._installed_set = set(inst_map)
        self._version_map = inst_map
        self._status_map = status_map
        self._local_path_cache.clear()
        market_names = frozenset(p.get("name", "") for p in self._all_plugins)
        self._local_extras_key = (status_map, market_names)
        self._local_extras_cache = extras
        self._recompute_view()
        self.changed.emit()

    # ── 代理 ────────────────────────────────────────────────

    def proxy_payload(self) -> dict:
        proxy = get_proxy_config()
        return {
            "enabled": bool(proxy.enabled),
            "mode": proxy.mode,
            "address": proxy.address,
            "system_proxy": detect_system_proxy() or "",
            "modes": [{"value": v, "label": label} for v, label in _PROXY_MODES],
            "texts": dict(_PROXY_TEXTS),
            "placeholders": dict(_PROXY_PLACEHOLDERS),
        }

    def proxy_toggle(self, checked: bool, mode: str, address: str) -> dict:
        if mode == "system" and checked and not detect_system_proxy():
            return {"ok": False, "message": "未检测到系统代理，请先在代理工具中开启「系统代理」"}
        ok, msg = get_proxy_config().validate(mode, address)
        if not ok:
            return {"ok": False, "message": f"请先填写有效地址: {msg}"}
        if get_proxy_config().save(checked, mode, address):
            stamp = time.strftime("%H:%M:%S")
            self.changed.emit()
            return {"ok": True, "message": f"已启用 {stamp}" if checked else f"已停用 {stamp}"}
        return {"ok": False, "message": "保存失败"}

    def proxy_mode(self, mode: str) -> dict:
        """切换模式：system 返回实时探测地址；其它保留用户已填文本"""
        if mode == "system":
            detected = detect_system_proxy() or ""
            msg = "" if detected else "未检测到系统代理，请在代理工具中开启「系统代理」"
            return {"ok": True, "address": detected, "readonly": True, "message": msg}
        return {"ok": True, "address": None, "readonly": False, "message": ""}

    def proxy_test(self, mode: str, address: str) -> dict:
        proxy = get_proxy_config()

        def _work():
            try:
                result = proxy.test_connection(mode, address)
            except Exception as e:  # noqa: BLE001
                result = (False, str(e))
            self._emitter.proxyTested.emit(result)

        threading.Thread(target=_work, daemon=True, name="marketplace-proxy-test").start()
        return {"ok": True}

    def _on_proxy_test_done(self, result) -> None:
        if isinstance(result, tuple) and len(result) == 2:
            ok, msg = result
        else:
            ok, msg = False, str(result)
        self.proxy_status.emit({"ok": bool(ok), "message": str(msg)})

    def proxy_save(self, enabled: bool, mode: str, address: str) -> dict:
        if mode == "system":
            address = detect_system_proxy() or ""
            if not address:
                return {"ok": False, "message": "未检测到系统代理，请先在代理工具中开启「系统代理」"}
        ok, msg = get_proxy_config().validate(mode, address)
        if not ok:
            return {"ok": False, "message": msg}
        if get_proxy_config().save(enabled, mode, address):
            self.changed.emit()
            return {"ok": True, "message": f"已保存 {time.strftime('%H:%M:%S')}"}
        return {"ok": False, "message": "保存失败"}

    # ── 下载 / 更新记录 ────────────────────────────────────

    def _records_payload(self) -> list:
        out = []
        for rec in get_records().get(limit=50):
            meta = rec.get("meta") or {}
            ts = rec.get("time", 0) or 0
            out.append(
                {
                    "action": rec.get("action", ""),
                    "name": rec.get("name", ""),
                    "display": _display_name(meta) or rec.get("name", ""),
                    "success": bool(rec.get("success")),
                    "error": rec.get("error", ""),
                    "time": ts,
                    "time_text": time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else "—",
                    "retryable": bool(rec.get("meta")),
                    "active": self._is_plugin_task_active(rec.get("name", "")),
                }
            )
        return out

    def retry_record(self, index: int) -> dict:
        records = get_records().get(limit=50)
        try:
            rec = records[int(index)]
        except IndexError, ValueError, TypeError:
            return {"ok": False, "message": "记录不存在"}
        meta = rec.get("meta")
        if not meta:
            return {"ok": False, "message": "缺少插件元数据，无法重试"}
        if rec.get("action") == "install":
            # 记录中的包和权限可能早已变化；无能力请求会直接入队，需授权时才返回 review_required。
            name = rec.get("name") or meta.get("name", "")
            return {"name": name, **self.install(name)}
        name = rec.get("name") or meta.get("name", "")
        return {"name": name, **self.update(name)}

    def clear_records(self) -> dict:
        try:
            get_records().clear()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Marketplace] 清空记录失败: {e}")
        self.changed.emit()
        return {"ok": True, "message": "已清空记录"}

    # ── 市场源 ──────────────────────────────────────────────

    @staticmethod
    def source_text(src_def: dict) -> str:
        src = src_def.get("source", {}) or {}
        return str(src.get("repo") or src.get("url") or "unknown")

    @staticmethod
    def source_link(src_def: dict) -> str:
        src = src_def.get("source", {}) or {}
        src_type = src.get("source") or src.get("type") or "url"
        if src_type == "github":
            return f"https://github.com/{src.get('repo', '')}"
        if src_type == "url":
            u = str(src.get("url", ""))
            if "raw.githubusercontent.com" in u:
                parts = u.replace("https://raw.githubusercontent.com/", "").split("/")
                if len(parts) >= 3:
                    return f"https://github.com/{parts[0]}/{parts[1]}"
            return u.replace(".git", "")
        return ""

    def _source_status(self, name: str) -> Optional[dict]:
        status = get_marketplace_manager().get_source_status(name)
        if status is None:
            return None
        ts = status.get("time", 0) or 0
        return {
            "ok": bool(status.get("ok")),
            "from_cache": bool(status.get("from_cache")),
            "plugins": int(status.get("plugins", 0) or 0),
            "time": ts,
            "time_text": time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else "—",
            "error": str(status.get("error") or ""),
        }

    def _sources_payload(self) -> list:
        mgr = get_marketplace_manager()
        out = []
        for src in mgr.get_sources():
            name = src.get("name", "")
            out.append(
                {
                    "name": name,
                    "builtin": bool(src.get("builtin")),
                    "source_text": self.source_text(src),
                    "link": self.source_link(src),
                    "status": self._source_status(name),
                    "checking": name in self._checking_sources,
                }
            )
        return out

    def check_source(self, name: str) -> dict:
        mgr = get_marketplace_manager()
        src_def = next((s for s in mgr.get_sources() if s.get("name") == name), None)
        if src_def is None:
            return {"ok": False, "message": "市场源不存在"}
        self._checking_sources.add(name)
        self.changed.emit()

        def _work():
            try:
                res = mgr.fetch_marketplace(src_def, force=True)
                self._emitter.sourceChecked.emit(name, res, "")
            except Exception as e:  # noqa: BLE001
                self._emitter.sourceChecked.emit(name, None, str(e))

        self._check_thread = threading.Thread(target=_work, daemon=True, name=f"marketplace-check-{name}")
        self._check_thread.start()
        return {"ok": True}

    def _on_source_checked(self, name: str, result, err: str) -> None:
        self._checking_sources.discard(name)
        if not err and isinstance(result, dict) and not result.get("_error"):
            self._merge_market_data(result)
        self.changed.emit()

    def add_source(self, text: str) -> dict:
        text = (text or "").strip()
        if not text:
            return {"ok": False, "message": "请输入市场源地址"}
        if text.startswith(("http://", "https://")):
            m = re.match(r"https?://github\.com/([^/]+/[^/]+?)(?:\.git)?/?$", text)
            if m:
                source = {"source": "github", "repo": m.group(1)}
            elif "raw.githubusercontent.com" in text:
                source = {"source": "url", "url": text}
            elif text.endswith(".json"):
                source = {"source": "url", "url": text}
            else:
                source = {"source": "url", "url": text.rstrip("/") + "/.claude-plugin/marketplace.json"}
        elif "/" in text and " " not in text:
            parts = text.split("/")
            if len(parts) == 2:
                source = {"source": "github", "repo": text}
            else:
                source = {"source": "url", "url": text}
        else:
            source = {"source": "url", "url": text}

        market_name = text.rstrip("/").split("/")[-1].replace(".git", "").replace(".json", "")
        if not market_name:
            market_name = text

        mgr = get_marketplace_manager()
        existing = {s["name"] for s in mgr.get_sources()}
        if market_name in existing:
            return {"ok": False, "message": f"{market_name} 已存在"}
        mgr.add_source(market_name, source, auto_update=False)
        self.changed.emit()
        self._async_refresh(force=False)
        return {"ok": True, "message": f"已添加 {market_name}"}

    def remove_source(self, name: str) -> dict:
        mgr = get_marketplace_manager()
        if not mgr.remove_source(name):
            return {"ok": False, "message": "移除失败"}
        self._plugin_data = [p for p in self._plugin_data if p.get("_marketplace") != name]
        if self._all_plugins:
            self._all_plugins = [p for p in self._all_plugins if p.get("_marketplace") != name]
        self._render_plugins(self._plugin_data)
        self._async_refresh(force=False)
        return {"ok": True, "message": f"已移除 {name}"}

    # ── 诊断导出 ────────────────────────────────────────────

    def export_diagnostics(self) -> dict:
        if self._diagnostics_busy:
            return {"ok": False, "message": "诊断采集中…"}
        self._diagnostics_busy = True
        self.changed.emit()

        def _work():
            try:
                text, err = collect_diagnostics(), ""
            except Exception as e:  # noqa: BLE001
                text, err = "", str(e)
            self._emitter.diagReady.emit(text, err)

        threading.Thread(target=_work, daemon=True, name="marketplace-diagnostics").start()
        return {"ok": True}

    def _on_diagnostics_ready(self, text: str, error: str) -> None:
        self._diagnostics_busy = False
        self.changed.emit()
        if error or not text:
            self.toast.emit({"text": f"诊断生成失败：{error or '未采集到内容'}", "tone": "danger"})
            return
        try:
            from PyQt5.QtWidgets import QApplication

            QApplication.clipboard().setText(text)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Marketplace] 复制诊断失败: {e}")
            self.toast.emit({"text": f"诊断已生成但复制失败：{str(e)[:120]}", "tone": "danger"})
            return
        self.toast.emit({"text": "诊断已复制，粘贴给 AI 即可排查", "tone": "ok"})

    # ── 详情 / 依赖 ────────────────────────────────────────

    def _local_path(self, name: str) -> Optional[Path]:
        if name in self._local_path_cache:
            return self._local_path_cache[name]
        try:
            path = find_local_plugin_path(name)
        except Exception:
            path = None
        self._local_path_cache[name] = path
        return path

    @staticmethod
    def _process_label(process):
        if process["pending"]:
            state = "正在准备"
        elif not process["ready"]:
            state = "不可用"
        elif process["dormant"]:
            state = "等待首次调用" if not process["starts"] else "已休眠"
        else:
            state = "运行中"
        fields = [
            state,
            f"第 {process['generation']} 代",
            f"启动 {process['starts']} 次",
            f"休眠 {process['sleeps']} 次",
        ]
        if process["sandbox"] == "scoped":
            fields.append("受限计算（实验）")
        elif process["sandbox"] == "wasi":
            fields.append("WASI 只读沙箱")
        if process["error"]:
            fields.append(f"最近异常 {process['error']}")
        return " · ".join(fields)

    def detail(self, name: str) -> dict:
        meta = self._find_plugin(name)
        if meta is None:
            return {"ok": False, "contents": [], "deps_missing": 0, "local_path": ""}
        path = self._local_path(name)
        installed = name in self._installed_set
        contents: list = []
        if installed and path is not None:
            raw = collect_plugin_contents(path)
            order = (
                ("skills", "技能"),
                ("mcp", "MCP"),
                ("commands", "命令"),
                ("agents", "Agents"),
                ("hooks", "Hooks"),
                ("themes", "主题"),
                ("tools", "工具"),
                ("ui", "UI"),
            )
            for key, label in order:
                vals = raw.get(key) or []
                if vals:
                    contents.append({"label": label, "value": "，".join(str(v) for v in vals)})

        managed = self._installed_grant(name) if installed else None
        if managed:
            problem = grants.permissions.grant_issue(managed[0], name, managed[1])
            contents.append({"label": "本地授权", "value": problem or "当前清单符合已确认范围"})
        if installed:
            try:
                status = extensions_manager().runtime_snapshot(name) or {}
                if process := status.get("process"):
                    contents.append({"label": "服务进程", "value": self._process_label(process)})
            except Exception as exc:
                logger.debug(f"[Marketplace] 读取 {name} 的服务状态失败 {type(exc).__name__}")
        deps_missing = 0
        plat_ok, _reason = self._compat_gate(meta)
        if installed and path is not None and plat_ok:
            try:
                inst = get_installer()
                manifest = inst._read_manifest_at(path)
                if manifest:
                    from drifox_zero.deps_loader import missing_pip_deps

                    deps_missing = len(missing_pip_deps(path, manifest) or [])
            except Exception:
                deps_missing = 0
        return {
            "ok": True,
            "contents": contents,
            "managed": bool(managed),
            "deps_missing": deps_missing,
            "local_path": str(path) if path else "",
        }

    def install_deps(self, name: str) -> dict:
        path = self._local_path(name)
        if path is None:
            return {"ok": False, "message": "找不到插件目录"}
        try:
            manifest = get_installer()._read_manifest_at(path)
        except Exception:
            manifest = None
        if not manifest:
            return {"ok": False, "message": "未找到插件清单"}

        def _work():
            try:
                from .deps_installer import DepsInstaller

                res = DepsInstaller().install(path, manifest)
                payload = {
                    "success": bool(getattr(res, "success", False)),
                    "missing": list(getattr(res, "missing", []) or []),
                    "log": list(getattr(res, "log", []) or []),
                }
            except Exception as e:  # noqa: BLE001
                payload = {"success": False, "missing": [], "log": [str(e)]}
            self._emitter.depsDone.emit(name, payload)

        threading.Thread(target=_work, daemon=True, name=f"marketplace-deps-{name}").start()
        return {"ok": True}

    def _on_deps_done(self, name: str, res: dict) -> None:
        if res.get("success"):
            self.toast.emit({"text": f"{name} 依赖已就绪", "tone": "ok"})
        else:
            n = len(res.get("missing") or [])
            tail = "；".join((res.get("log") or [])[-3:]) or "安装失败"
            text = f"{name} 依赖安装失败" + (f"（缺 {n} 项）" if n else "")
            self.toast.emit({"text": f"{text}：{tail}", "tone": "danger"})
        self.detail_changed.emit({"name": name})

    # ── 打开外部 ────────────────────────────────────────────

    def open_url(self, url: str) -> dict:
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            return {"ok": False}
        try:
            from drifox_zero.sdk import caps_for

            route = caps_for("ui.url.open", surface="ui")
            if not (route(url) if route else webbrowser.open(url)):
                return {"ok": False}
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Marketplace] 打开链接失败: {e}")
            return {"ok": False}
        return {"ok": True}

    def open_plugin_dir(self, name: str) -> dict:
        path = self._local_path(name)
        if path is None:
            return {"ok": False, "message": "找不到插件目录"}
        try:
            target = Path(path)
            if not target.is_absolute():
                target = (Path.cwd() / target).resolve()
            if os.name == "nt":
                subprocess.Popen(["explorer", "/select,", os.path.normpath(str(target))])
            elif sys.platform == "darwin":
                subprocess.Popen(["open", "-R", str(target)])
            else:
                subprocess.Popen(["xdg-open", str(target)])
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Marketplace] 打开插件目录失败: {e}")
            return {"ok": False}
        return {"ok": True}

    # ── 快照 ────────────────────────────────────────────────

    def _compat_gate(self, meta: dict) -> tuple[bool, str]:
        plat_ok_platform, platform_reason = check_platform(meta)
        ver_ok, ver_reason = check_host_compat(meta)
        plat_ok = plat_ok_platform
        reason = platform_reason
        if not ver_ok:
            plat_ok = False
            reason = ver_reason
        return plat_ok, reason

    def _kickoff_icons(self, plugins: list) -> None:
        """为缺少本地/缓存图标的可见插件后台拉取远程图标（按主题）"""
        from . import _squircle_avatar as avatar_mod

        dark = _is_dark()
        theme = "dark" if dark else "light"
        tasks = []
        for p in plugins or []:
            name = p.get("name", "") or ""
            if not name:
                continue
            local_path = self._local_path(name)
            if local_path is not None and _resolve_local_icon(local_path, p, dark) is not None:
                continue
            if any(
                avatar_mod._cache_hit(name, t) is not None for t in (("dark", "light") if dark else ("light", "dark"))
            ):
                continue
            urls = resolve_remote_icon_urls(p)
            if not urls:
                continue
            candidates = urls.get(theme) or urls.get("light", [])
            if isinstance(candidates, str):
                candidates = [candidates]
            candidates = [u for u in candidates if u]
            if not candidates:
                continue
            key = (name, theme)
            if key in self._icons_fetching or key in self._icons_failed:
                continue
            self._icons_fetching.add(key)
            tasks.append((name, theme, candidates))
        for name, theme, candidates in tasks:
            threading.Thread(
                target=self._fetch_icon_worker,
                args=(name, theme, candidates),
                daemon=True,
                name=f"marketplace-icon-{name}",
            ).start()

    def _fetch_icon_worker(self, name: str, theme: str, candidates: list) -> None:
        """按候选 URL + 代理配置拉取图标并写缓存"""
        from . import _squircle_avatar as avatar_mod
        from ._squircle_avatar import _ICON_CACHE_EXTS

        mgr = get_marketplace_manager()
        for url in candidates:
            try:
                resp = mgr._http_get(url, timeout=8, follow_redirects=True)
                data = resp.content
                if not data:
                    continue
                ext = Path(urlparse(url).path).suffix.lower()
                if ext not in _ICON_CACHE_EXTS:
                    ext = ".svg"
                cache = avatar_mod._icon_cache_dir() / f"{name}__{theme}{ext}"
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_bytes(data)
                self._emitter.iconsFetched.emit(name, theme)
                return
            except Exception:  # noqa: BLE001
                continue
        self._icons_failed.add((name, theme))

    def _on_icons_fetched(self, name: str, theme: str) -> None:
        """合并短时间内到达的图标下载，避免逐张全量重推快照"""
        self._icons_fetching.discard((name, theme))
        for key in list(self._icons_fetching):
            if key[0] == name:
                self._icons_fetching.discard(key)
        self._icon_cache.clear()
        if self._icon_flush_timer is None:
            self._icon_flush_timer = QTimer(self)
            self._icon_flush_timer.setSingleShot(True)
            self._icon_flush_timer.setInterval(150)
            self._icon_flush_timer.timeout.connect(self._flush_icon_update)
        if not self._icon_flush_timer.isActive():
            self._icon_flush_timer.start()

    def _flush_icon_update(self) -> None:
        self.changed.emit()

    def _icon_for(self, p: dict, name: str) -> str:
        dark = _is_dark()
        local_path = self._local_path(name)
        key = (name, str(local_path) if local_path else "", dark)
        if key in self._icon_cache:
            return self._icon_cache[key]
        data = ""
        try:
            if local_path is not None:
                inst = get_installer()
                manifest = getattr(inst, "_manifest_cache", {}).get(name)
                if manifest is None:
                    manifest = self._read_manifest_quick(local_path)
                icon_path = _resolve_local_icon(local_path, manifest, dark)
                data = _icon_data_uri(icon_path)
            if not data:
                cached = _resolve_cached_remote_icon(name, p, dark)
                data = _icon_data_uri(cached)
        except Exception:
            data = ""
        self._icon_cache[key] = data
        return data

    @staticmethod
    def _read_manifest_quick(plugin_dir: Path) -> Optional[dict]:
        try:
            for meta_dir in (".drifox-plugin", ".claude-plugin"):
                mp = plugin_dir / meta_dir / "plugin.json"
                if mp.exists():
                    return json.loads(mp.read_text(encoding="utf-8"))
        except Exception:
            pass
        return None

    def _plugin_payload(self, p: dict) -> dict:
        name = p.get("name", "") or ""
        installed, has_update, local_ver, status = self._row_state(p)
        plat_ok_platform, platform_reason = check_platform(p)
        ver_ok, ver_reason = check_host_compat(p)
        plat_ok = plat_ok_platform
        plat_reason = platform_reason
        if not ver_ok:
            plat_ok = False
            plat_reason = ver_reason

        author_name, author_url = _authored_by(p)
        tags = p.get("_cached_tags")
        if tags is None:
            tags = compute_tags(p)
        downloads = p.get("downloads")
        downloads = downloads if isinstance(downloads, int) and downloads >= 0 else None
        task = self._task_for(name)
        busy = task is not None
        queued = self._is_queued(task) if task is not None else False
        busy_text = (task.get("progress_text") or task.get("busy_text") or "") if task else ""
        cancellable = self._is_cancellable(task) if task else False
        progress = task.get("progress") if task else None
        try:
            initial = extract_initials(_display_name(p) or name)
            color = name_color(name) if name else "rgba(128,128,128,0.5)"
        except Exception:
            initial, color = (name[:1] or "?"), "rgba(128,128,128,0.5)"
        return {
            "name": name,
            "display": _display_name(p),
            "description": p.get("description", "") or "",
            "version": str(p.get("version", "") or ""),
            "author": author_name,
            "author_url": author_url,
            "license": str(p.get("license", "") or ""),
            "categories": list(p.get("categories", []) or []),
            "tags": [str(t) for t in (tags or [])],
            "downloads": downloads,
            "marketplace": p.get("_marketplace", "") or "",
            "homepage": compute_homepage(p),
            "platforms": list(p.get("platforms", []) or []) if isinstance(p.get("platforms"), list) else [],
            "min_host_version": str(p.get("min_host_version", "") or ""),
            "host_version": host_version_string(),
            "platform_ok": bool(plat_ok_platform),
            "platform_reason": str(platform_reason or ""),
            "version_ok": bool(ver_ok),
            "version_reason": str(ver_reason or ""),
            "plat_ok": bool(plat_ok),
            "plat_reason": str(plat_reason or ""),
            "installed": bool(installed),
            "has_update": bool(has_update),
            "local_version": str(local_ver or ""),
            "status": str(status or ""),
            "busy": bool(busy),
            "queued": bool(queued),
            "busy_text": busy_text,
            "cancellable": bool(cancellable),
            "progress": progress,
            "local_only": bool(p.get("_local_only")),
            "icon": self._icon_for(p, name),
            "initial": initial,
            "color": color,
        }

    def snapshot(self) -> dict:
        """构建给前端的完整状态快照

        列表 payload 按页下发（`_PAGE_SIZE`），避免几百个插件一次性做图标
        解析 + JSON 传输 + 前端全量建 DOM；`matched` 仍保留全量名字。
        """
        self._recompute_view()
        view_plugins = self._view_plugins()
        matched = self._matched
        featured = self._current_filter == "featured"
        matched_names = [p.get("name", "") for p in matched]
        if featured:
            # 精选页只渲染 explore 分组点名的卡片，不能被分页窗口截断
            by_name = {p.get("name", ""): p for p in view_plugins}
            wanted = []
            seen = set()
            for sec in self._explore_sections:
                for n in sec.get("plugins", []) or []:
                    if n in by_name and n not in seen:
                        seen.add(n)
                        wanted.append(n)
            payloads = [self._plugin_payload(by_name[n]) for n in wanted]
            has_more = False
        else:
            page = matched[: max(_PAGE_SIZE, self._page_limit)]
            payloads = [self._plugin_payload(p) for p in page]
            has_more = len(matched) > len(payloads)
        self._kickoff_icons(view_plugins if featured else page)
        installed_count = sum(1 for p in view_plugins if p.get("name", "") in self._installed_set)
        updates = [
            p.get("name", "")
            for p in view_plugins
            if p.get("name", "") in self._installed_set and self._has_update(p, True)
        ]
        return {
            "tab": self._tab,
            "filter": self._current_filter,
            "query": self._query,
            "sort": self._sort_mode,
            "active_tags": sorted(self._active_tags),
            "tags_filtered": self._tags_filtered,
            "source_filter": self._source_filter,
            "active_sources": sorted(self._active_sources),
            "sources_filtered": self._sources_filtered,
            "loading": self._loading,
            "has_market_data": bool(self._all_plugins),
            "plugins": payloads,
            "matched": matched_names,
            "matched_total": len(matched_names),
            "has_more": has_more,
            "explore": list(self._explore_sections),
            "counts": {
                "all": len(view_plugins),
                "installed": installed_count,
                "uninstalled": len(view_plugins) - installed_count,
                "updates": len(updates),
            },
            "updates": updates,
            "update_count": len(updates),
            "tag_counts": dict(self._tag_counts),
            "source_counts": dict(self._source_counts),
            "source_total": self._source_total,
            "sources": self._sources_payload(),
            "records": self._records_payload(),
            "proxy": self.proxy_payload(),
            "diagnostics_busy": self._diagnostics_busy,
        }

    # ── 清理兼容（无 QThread，线程均为 daemon） ────────────

    def _cleanup_worker(self) -> None:
        for task in list(self._active_tasks.values()):
            token = task.get("token")
            if token is not None:
                try:
                    token.cancel()
                except Exception:
                    pass
        self._active_tasks.clear()
        self._task_active = False
        self._active_task = None

    def _cleanup_fetch_worker(self) -> None:
        self._worker_gen += 1
        self._fetch_worker = None

    def _cleanup_check_worker(self) -> None:
        self._check_thread = None

    def _cleanup_dl_fetch_worker(self) -> None:
        self._dl_fetch_thread = None
        self._dl_worker = None

    def _cleanup_rs_worker(self) -> None:
        self._rs_fetch_thread = None
        self._rs_worker = None
