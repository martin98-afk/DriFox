# -*- coding: utf-8 -*-
"""
系统工具插件 — 网络工具（自包含实现）

websearch / webfetch 完全自包含：httpx/html2text/bs4 直接实现，
API key 优先读环境变量，未设置时使用插件内置默认值（主程序不再注入）。
webfetch 优先走 TinyFish Fetch API（真浏览器渲染，JS 动态页面可抓），
未配置 key 或请求失败时回退本地 httpx/bs4 实现。
"""

import hashlib
import re
import threading
from collections import OrderedDict
from typing import TYPE_CHECKING, Optional
from urllib.parse import urlsplit

from drifox_zero.sdk import ToolResult, make_summarize_from_preview, use
from loguru import logger

plugin_config_store = use("service.extension_host:plugin_config_store")

GROUP_NETWORK = "网络"

# [PERF] 重型依赖仅在真正抓取网页时导入：启动路径要 import 每个插件工具模块
# 构建 schema/权限表，httpx+bs4 顶层导入占 ~570ms（profiler 实测）。
if TYPE_CHECKING:
    import html2text
    import httpx
    from bs4 import BeautifulSoup

_NEWLINE_PATTERN = re.compile(r"\n{3,}")

# 共享 httpx 客户端（连接池复用）
_http_client: "Optional[httpx.Client]" = None
_client_lock = threading.Lock()
_migration_lock = threading.Lock()


def _get_client() -> "httpx.Client":
    import httpx

    global _http_client
    with _client_lock:
        if _http_client is None:
            _http_client = httpx.Client(
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) DriFox/1.0"},
                follow_redirects=True,
                timeout=15,
            )
        return _http_client


# ── E1 插件配置契约：schema 声明在 plugin.json（config_schema），存储走 PluginConfigStore ──


_PLUGIN_NAME = "system-web"
# 拆分前的宿主插件名：搜索 Key 曾存在 system-tools 的 config.json 里
_LEGACY_PLUGIN_NAME = "system-tools"


def _ensure_migrated() -> None:
    """旧存储一次性迁移到本插件（幂等）。

    两级来源：
    1. <app_data>/tools/web_search_keys.json（更早的单文件存储）
    2. plugin_data/system-tools/config.json（本轮拆分前的宿主插件配置）
    新存储已有内容时静默跳过。

    路径一律从 PluginConfigStore 反推（`<app_data>/plugin_data/<name>/config.json`
    上溯两级），不走 sdk.get_app_data_dir —— 后者是 SDK 的缓存符号，测试里改名
    数据目录时不生效。
    """


    store = plugin_config_store.PluginConfigStore()
    legacy_keys = {"tavily_api_key": "tavily_api_key", "tinyfish_api_key": "tinyfish_api_key"}

    try:
        app_data = store._path(_PLUGIN_NAME).parent.parent.parent
    except Exception:  # noqa: BLE001 - 路径不可推断时放弃迁移（不影响读取默认值）
        return

    legacy_file = app_data / "tools" / "web_search_keys.json"
    if legacy_file.exists():
        if store.migrate(_PLUGIN_NAME, legacy_file, key_map=legacy_keys):
            return

    # 拆分承继：system-tools 配置里的搜索 Key 搬到 system-web（两边键名一致）
    # 仅在新插件尚无配置文件时搬一次，避免覆盖用户在新插件里改过的值
    new_cfg = store._path(_PLUGIN_NAME)
    if new_cfg.exists():
        return
    carried = {}
    for key in legacy_keys:
        try:
            old_val = store.get(_LEGACY_PLUGIN_NAME, key)
        except Exception:
            old_val = None
        if old_val:
            carried[key] = old_val
    if carried:
        store.set_values(_PLUGIN_NAME, carried)


def _api_key(tool_ctx, name: str) -> str:
    """读取搜索服务 API key：环境变量 → 插件配置 → schema 默认（E1 三级链）

    - 环境变量：TAVILY_API_KEY / TINYFISH_API_KEY（最高优先级）
    - 插件配置：plugin.config.read 能力（plugin.json config_schema 声明）
    - 默认值：plugin.json config_schema.default（内置兜底）

    取值链由宿主 PluginConfigStore 实现，插件不直连该模块。
    """
    with _migration_lock:
        _ensure_migrated()
    from drifox_zero.sdk import caps_for

    key = "tavily_api_key" if name == "TAVILY_API_KEY" else "tinyfish_api_key"
    try:
        read = caps_for("plugin.config.read")
        val = read(key, "")
    except Exception as e:  # noqa: BLE001 - 能力不可用时按未配置处理
        logger.warning(f"[system-web] 读取插件配置失败: {e}")
        return ""
    return str(val or "")


_WEBSEARCH_SCHEMA = {
    "type": "function",
    "function": {
        "name": "websearch",
        "description": "关键词搜网页。已有网址需读正文用 webfetch。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "关键词"},
                "num_results": {"type": "integer", "minimum": 1, "description": "结果数量"},
            },
            "required": ["query"],
        },
    },
}


def _websearch_impl(tool_ctx, **kwargs):
    query = kwargs.get("query", "")
    num_results = kwargs.get("num_results", 10)
    if type(num_results) is not int or num_results < 1:
        return ToolResult(False, error="num_results 必须为正整数")
    if not query:
        return ToolResult(False, error="query 不能为空")

    # ── 1. Tavily（独立索引，含全文内容）──
    tavily_key = _api_key(tool_ctx, "TAVILY_API_KEY")
    if tavily_key:
        try:
            response = _get_client().post(
                "https://api.tavily.com/search",
                headers={"Authorization": f"Bearer {tavily_key}", "Content-Type": "application/json"},
                json={
                    "query": query,
                    "search_depth": "basic",
                    "max_results": num_results,
                    "include_answer": False,
                },
                timeout=15,
            )
            if response.status_code == 401:
                logger.warning("[WebTools] Tavily key invalid")
            elif response.status_code == 429:
                logger.warning("[WebTools] Tavily rate limited")
            else:
                response.raise_for_status()
                data = response.json()
                results = []
                for item in data.get("results", [])[:num_results]:
                    title = item.get("title", "")
                    link = item.get("url", "")
                    snippet = (item.get("content") or item.get("snippet") or "")[:400]
                    if title and link:
                        results.append(f"**{title}**\n{link}\n{snippet}")
                if results:
                    return ToolResult(
                        True,
                        content=f"搜索结果 ({len(results)}):\n\n" + "\n\n".join(results),
                    )
        except Exception as e:
            logger.warning(f"[WebTools] Tavily error: {e}")

    # ── 2. TinyFish（无限免费兜底）──
    tinyfish_key = _api_key(tool_ctx, "TINYFISH_API_KEY")
    if tinyfish_key:
        try:
            response = _get_client().get(
                "https://api.search.tinyfish.ai",
                headers={"X-API-Key": tinyfish_key},
                params={"query": query, "count": min(num_results, 20)},
                timeout=15,
            )
            if response.status_code == 401:
                logger.warning("[WebTools] TinyFish key invalid")
            elif response.status_code == 429:
                logger.warning("[WebTools] TinyFish rate limited")
            else:
                response.raise_for_status()
                data = response.json()
                results = []
                for item in data.get("results", [])[:num_results]:
                    title = item.get("title", "")
                    link = item.get("url", "")
                    snippet = item.get("snippet", "")
                    if title and link:
                        results.append(f"**{title}**\n{link}\n{snippet}")
                if results:
                    return ToolResult(
                        True,
                        content=f"搜索结果 ({len(results)}):\n\n" + "\n\n".join(results),
                    )
        except Exception as e:
            logger.warning(f"[WebTools] TinyFish error: {e}")

    return ToolResult(False, error="搜索失败：无可用搜索引擎（未配置 API key 或请求失败）")


_WEBFETCH_SCHEMA = {
    "type": "function",
    "function": {
        "name": "webfetch",
        "description": "读取网页正文。长页按 next_offset 续读；传 snapshot 复用同一版正文。",
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "网页URL"},
                "format": {"type": "string", "enum": ["html", "text", "markdown"]},
                "offset": {"type": "integer", "minimum": 0, "description": "正文字符偏移，默认 0"},
                "max_chars": {"type": "integer", "minimum": 1, "description": "每页正文字符数，默认 6000"},
                "snapshot": {"type": "string", "description": "续读时传上一页返回的版本号"},
            },
            "required": ["url"],
        },
    },
}


# 只缓存需要续读的页面，按会话、URL、格式和正文版本隔离。
_pages = OrderedDict()
_pages_lock = threading.Lock()
_CACHE_CHARS = 2_000_000


def _web_page(text, offset, size, scope, requested, cached=False):
    end = offset + size
    if not requested and offset == 0 and end >= len(text):
        return ToolResult(True, content=text)
    digest = requested if cached else hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]
    if requested and requested != digest:
        return ToolResult(False, error="网页正文已更新，请从 offset=0 开始读取新版")
    if offset > len(text):
        return ToolResult(False, error=f"offset 超出正文长度 {len(text)}")
    if end < len(text):
        if scope[0] and len(text) <= _CACHE_CHARS:
            with _pages_lock:
                key = (*scope, digest)
                _pages[key] = text
                _pages.move_to_end(key)
                while len(_pages) > 16 or sum(map(len, _pages.values())) > _CACHE_CHARS:
                    _pages.popitem(last=False)
        header = f"next_offset={end} snapshot={digest}"
    else:
        header = "has_more=false"
    return ToolResult(True, content=f"[{header}]\n{text[offset:end]}")


def _tinyfish_fetch(tool_ctx, url: str, fmt: str):
    """TinyFish Fetch API 抓取（真浏览器渲染，JS 动态页面可抓）。

    成功返回完整正文；未配置 key、请求失败或结果为空返回 None（调用方回退本地实现）。
    """
    key = _api_key(tool_ctx, "TINYFISH_API_KEY")
    if not key:
        return None
    try:
        response = _get_client().post(
            "https://api.fetch.tinyfish.ai",
            headers={"X-API-Key": key, "Content-Type": "application/json"},
            json={"urls": [url], "format": fmt},
            timeout=30,
        )
        if response.status_code in (401, 403):
            logger.warning("[WebTools] TinyFish fetch key invalid")
            return None
        if response.status_code == 429:
            logger.warning("[WebTools] TinyFish fetch rate limited")
            return None
        response.raise_for_status()
        data = response.json()
        for err in data.get("errors") or []:
            logger.warning(f"[WebTools] TinyFish fetch error: {err.get('url')}: {err.get('error')}")
        results = data.get("results") or []
        text = (results[0].get("text") or "") if results else ""
        if not text:
            return None
        return text
    except Exception as e:
        logger.warning(f"[WebTools] TinyFish fetch error: {e}")
        return None


def _is_loopback_page(url: str) -> bool:
    from ipaddress import ip_address

    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return False
        host = parts.hostname.rstrip(".")
        return host == "localhost" or ip_address(host).is_loopback
    except ValueError:
        return False


def _webfetch_impl(tool_ctx, **kwargs):
    url = kwargs.get("url", "")
    fmt = kwargs.get("format", "markdown")
    offset = kwargs.get("offset", 0)
    max_chars = kwargs.get("max_chars", 6000)
    if type(offset) is not int or type(max_chars) is not int:
        return ToolResult(False, error="offset 和 max_chars 必须是整数")
    if offset < 0 or max_chars < 1 or fmt not in ("markdown", "text", "html"):
        return ToolResult(False, error="需要 offset ≥ 0、max_chars ≥ 1，格式为 markdown/text/html")
    if not url:
        return ToolResult(False, error="url 不能为空")

    scope = (tool_ctx.get("session_id", ""), url, fmt)
    requested = kwargs.get("snapshot", "")
    if not isinstance(requested, str):
        return ToolResult(False, error="snapshot 必须是字符串")
    if requested:
        with _pages_lock:
            cached = _pages.get((*scope, requested))
        if scope[0] and cached is not None:
            return _web_page(cached, offset, max_chars, scope, requested, cached=True)

    # 本机预览页只在本机读取，避免向远端渲染服务或系统代理传递本地链接。
    local_page = _is_loopback_page(url)
    if not local_page and fmt in ("markdown", "html"):
        text = _tinyfish_fetch(tool_ctx, url, fmt)
        if text is not None:
            return _web_page(text, offset, max_chars, scope, requested)
        logger.warning("[WebTools] TinyFish fetch unavailable, falling back to local fetch")

    import html2text
    import httpx
    from bs4 import BeautifulSoup

    try:
        if local_page:
            response = httpx.get(url, trust_env=False, timeout=15, follow_redirects=False)
        else:
            response = _get_client().get(url)
        response.raise_for_status()
        html_content = response.text
        if fmt == "html":
            return _web_page(html_content, offset, max_chars, scope, requested)
        soup = BeautifulSoup(html_content, "html.parser")
        for element in soup(["script", "style", "nav", "footer", "header", "aside", "iframe", "noscript"]):
            element.decompose()
        if fmt == "text":
            text = soup.get_text(separator="\n")
            clean_text = _NEWLINE_PATTERN.sub("\n", text).strip()
            return _web_page(clean_text, offset, max_chars, scope, requested)
        # markdown
        h = html2text.HTML2Text()
        h.ignore_links = False
        h.ignore_images = True
        h.body_width = 0
        h.ignore_emphasis = False
        md = h.handle(str(soup))
        md = _NEWLINE_PATTERN.sub("\n\n", md).strip()
        return _web_page(md, offset, max_chars, scope, requested)
    except httpx.HTTPStatusError as e:
        return ToolResult(False, error=f"HTTP {e.response.status_code}: {url}")
    except Exception as e:
        return ToolResult(False, error=f"Fetch error: {str(e)}")


def _preview_websearch(tool_args: dict) -> str:
    query = tool_args.get("query", "")
    return f'搜索 "{query}"' if query else "网络搜索"


def _preview_webfetch(tool_args: dict) -> str:
    # 预览只给 URL：工具名已在卡片标题位，正文再写一遍「获取网页」是重复
    url = str(tool_args.get("url", "") or "").strip()
    return url or "网页"


def _webfetch_preview_target(tool_args: dict, result) -> str:
    """标题可点：target 即目标网页地址。
    只在结果存在且地址是 http/https 时给出，其余返回空保持纯文本标题。
    """
    url = str((tool_args or {}).get("url", "") or "").strip()
    if not url or not re.match(r"^https?://", url, re.IGNORECASE):
        return ""
    return url


def _webfetch_open_preview(url: str) -> None:
    """调用当前前端注册的打开网页能力，无可用前端时保留纯文本预览。"""
    from drifox_zero.sdk import caps_for

    if open_url := caps_for("ui.url.open", surface="ui"):
        open_url(url)


def register(registry):
    registry.register(
        "websearch",
        _WEBSEARCH_SCHEMA,
        impl=_websearch_impl,
        danger="safe",
        icon="websearch",
        cn_name="网页搜索",
        group=GROUP_NETWORK,
        description="网络关键词搜索",
        aliases=["WebSearch", "web_search", "SearchWeb"],
        preview=_preview_websearch,
        summarize=make_summarize_from_preview(_preview_websearch),
        metadata={"legacy_services": (), "permission_arg": "query", "discovery_intent": "web_search"},
    )
    registry.register(
        "webfetch",
        _WEBFETCH_SCHEMA,
        impl=_webfetch_impl,
        danger="safe",
        icon="websearch",
        cn_name="抓取网页",
        group=GROUP_NETWORK,
        description="获取网页内容",
        aliases=["WebFetch", "Fetch", "FetchPage", "FetchUrl"],
        preview=_preview_webfetch,
        summarize=make_summarize_from_preview(_preview_webfetch),
        metadata={
            "legacy_services": (),
            "permission_arg": "url",
            "discovery_intent": "web_fetch",
            "preview_target": _webfetch_preview_target,
            "open_preview": _webfetch_open_preview,
        },
    )
