# -*- coding: utf-8 -*-
"""OpenAI client 构造辅助：无 API key 时剥离 Authorization 头，实现免 key 匿名调用。

背景：
- openai SDK 构造 client 强制要求非空 api_key（空字符串直接抛 OpenAIError），
  且 api_key 非空时必然发送 `Authorization: Bearer <key>` 头。
- 对免 key 端点（OpenCode 免费模型、本地 Ollama 等）：
  - 服务端不校验 key 或支持匿名调用 → 应不带 Authorization 头
  - 传占位 key 反而可能被拒（实测 OpenCode 对 `Bearer not-needed` 返回 401 Invalid API key）
- 因此：api_key 为空时用自定义 transport 剥离 authorization 头，实现真正的免 key 调用；
  云端认证端点无 key 时请求发出后服务端返回 401，走现有错误处理。
"""

import threading
import time

import httpx
from loguru import logger

from .tls_trust import system_ssl_context

# 占位值：SDK 构造 client 要求非空 api_key，剥头后该值不会出现在请求中
_PLACEHOLDER_API_KEY = "not-needed"

# 版本一致性自检（只做一次，进程级）
_VERSION_HYGIENE_CHECKED = False


def _check_http_stack_hygiene() -> None:
    """检测 httpx / httpcore 是否来自同一处安装，不一致时告警一次。

    背景（2026-12-07 线上事故）：插件 deps 目录可能装着另一份 httpx。两份同存
    时，一侧构造的 ``httpx.Timeout`` 交给另一侧的 ``Timeout()``/``Client()``，
    ``isinstance`` 判断失配 → 整个 Timeout 对象被塞进 ``read``/``connect`` 槽
    → httpcore 调 ``socket.settimeout(Timeout)`` 抛 TypeError：
        'httpx.Timeout' object cannot be interpreted as an integer or float
    openai 的 ``_base_client`` 把它包成 ``APIConnectionError("Connection error.")``，
    真实原因只在 ``__cause__`` 里。表象是「所有模型对话一律 connection error，
    重启才恢复」，线上排查成本极高（本次耗时数小时）。

    本检查不做修复（修复在 deps_loader 的注入顺序与安装器 constraint），
    只保证下次出现同类问题时日志能一眼指明方向。
    """
    global _VERSION_HYGIENE_CHECKED
    if _VERSION_HYGIENE_CHECKED:
        return
    _VERSION_HYGIENE_CHECKED = True
    try:
        import httpcore
        from pathlib import Path as _Path

        httpx_dir = _Path(getattr(httpx, "__file__", "") or "").resolve().parent
        core_dir = _Path(getattr(httpcore, "__file__", "") or "").resolve().parent
        httpx_site = httpx_dir.parent
        core_site = core_dir.parent
        if httpx_site == core_site:
            return  # 同一 site-packages（或同一 deps 目录）：正常
        logger.warning(
            f"[HTTP] httpx 与 httpcore 来自不同安装位置，可能出现跨副本类型失配"
            f"（socket.settimeout TypeError → APIConnectionError）："
            f"httpx={httpx.__version__} @ {httpx_site}；"
            f"httpcore={getattr(httpcore, '__version__', '?')} @ {core_site}。"
            f"通常由插件 deps 目录自带的 httpx 副本引起，可删除该副本或让注入顺序靠后。"
        )
    except Exception:
        pass  # 自检本身绝不能影响建 client

# openai resources 子模块预导入锁：防止多线程首次访问 client.chat/client.responses
# 时并发 import 子模块，触发 Python 3.14 import 锁死锁检测
# （_ModuleLock deadlock，见 openai/_module_client.py 的 LazyProxy 懒加载机制）
_OPENAI_RESOURCES_LOCK = threading.Lock()
_OPENAI_RESOURCES_LOADED = False

_OPENAI_RESOURCES_MODULES = (
    "openai.resources.chat",
    "openai.resources.chat.completions",
    "openai.resources.responses",
    "openai.resources.responses.responses",
    "openai.resources.completions",
    "openai.resources.embeddings",
    "openai.resources.models",
    # 插件常用端点（gpt-image-2 → images，voice-reply → audio）
    "openai.resources.images",
    "openai.resources.audio",
    "openai.resources.files",
)


def preload_openai_resources() -> None:
    """预导入 openai resources 子模块，消除运行时多线程并发导入死锁。

    openai SDK 的 client.chat / client.responses 等是 LazyProxy 懒加载：
    首次访问才 import 对应子模块（openai.resources.chat 等）。
    多个 worker 线程（对话/子智能体/压缩/摘要）首次同时访问不同端点时，
    Python 3.14 的 import 锁会检测到循环等待并抛 deadlock。

    桌面首次编辑草稿、单次 CLI 发现组件期间可并发预加载。空窗口仍不导入。
    若提前加载未完成，首次构造客户端时使用同一把锁等待。
    """
    global _OPENAI_RESOURCES_LOADED
    if _OPENAI_RESOURCES_LOADED:
        return
    with _OPENAI_RESOURCES_LOCK:
        if _OPENAI_RESOURCES_LOADED:
            return
        import importlib

        # SDK 本身不可用时保留重试机会，避免对每个端点重复尝试失败的根模块导入。
        importlib.import_module("openai")
        for module_name in _OPENAI_RESOURCES_MODULES:
            try:
                importlib.import_module(module_name)
            except Exception:
                # 单个子模块导入失败不影响其它模块（如 realtime 依赖额外包）
                continue
        _OPENAI_RESOURCES_LOADED = True


class _StripAuthTransport(httpx.HTTPTransport):
    """请求发出前移除 Authorization 头，实现免 key 匿名调用"""

    def handle_request(self, request):
        request.headers.pop("authorization", None)
        return super().handle_request(request)


def _preload_in_background():
    try:
        preload_openai_resources()
    except Exception:
        logger.debug("SDK 预加载失败，交给请求线程重试")


def build_openai_client(
    api_key: str, base_url: str, timeout=None, extra_headers=None, *, preparation=None, draft=False
):
    """构造 OpenAI client。

    参数：
        api_key: 配置中的 API_KEY（可能为空）
        base_url: API 端点
        timeout: SDK 超时（float / httpx.Timeout），None 表示不覆盖默认
        extra_headers: client 级默认请求头（如 OpenCode 的 x-opencode-session、
            服务商伪装头）；由 resolve_extra_headers 解析后传入
        preparation: 会话首次 Chat 请求允许并行准备 HTTPS 时传入的耗时记录。
        draft: 用户正在输入时，即使 SDK 已加载也允许提前握手。

    返回：
        openai.OpenAI 实例。api_key 为空时不发送 Authorization 头。
    """
    from .model_http import LOCAL_MODEL_MOUNTS, instrument_client, preconnect_https

    api_key = (api_key or "").strip()
    # 普通发送只在 SDK 冷启动时并行握手，输入期还可利用用户编辑的时间。
    raw = None
    if (
        preparation is not None
        and (draft or not _OPENAI_RESOURCES_LOADED)
        and api_key
        and base_url
        and base_url.startswith("https://")
        and httpx.URL(base_url).host not in {"localhost", "127.0.0.1", "::1"}
    ):
        if not _OPENAI_RESOURCES_LOADED and not _OPENAI_RESOURCES_LOCK.locked():
            threading.Thread(target=_preload_in_background, name="ModelSdkColdStart", daemon=True).start()
        # 对齐 OpenAI 默认 HTTP/1.1 客户端的连接上限、重定向及请求超时。
        raw = instrument_client(
            httpx.Client(
                timeout=timeout,
                follow_redirects=True,
                limits=httpx.Limits(max_connections=1000, max_keepalive_connections=100),
            )
        )
        start = time.monotonic()
        if preconnect_https(raw, base_url):
            preparation["preconnect_ms"] = round((time.monotonic() - start) * 1000, 1)
        else:
            raw.close()
            raw = None

    # 预加载仍在进行时，先等待同一把锁，避免两个线程按相反顺序导入 SDK。
    try:
        preload_openai_resources()
        from openai import OpenAI
    except Exception:
        if raw is not None:
            raw.close()
        raise

    # 版本一致性自检（进程级一次）：插件 deps 带进第二份 httpx 时提前留痕
    _check_http_stack_hygiene()

    kwargs: dict = {"api_key": api_key or _PLACEHOLDER_API_KEY, "base_url": base_url}
    if timeout is not None:
        kwargs["timeout"] = timeout
    if extra_headers:
        kwargs["default_headers"] = {str(k): str(v) for k, v in dict(extra_headers).items()}
    if raw is not None:
        kwargs["http_client"] = raw
    elif not api_key:
        # 免 key 调用：自定义 transport 剥离 authorization 头；
        # verify 传系统证书链 context（None 时 httpx 走默认 certifi 验证）
        kwargs["http_client"] = httpx.Client(
            timeout=timeout,
            transport=_StripAuthTransport(),
            verify=system_ssl_context(),
        )
    elif base_url and httpx.URL(base_url).host in {"localhost", "127.0.0.1", "::1"}:
        from openai import DefaultHttpxClient

        kwargs["http_client"] = DefaultHttpxClient(mounts=LOCAL_MODEL_MOUNTS)
    # 发送次数归调用方管理，SDK 不再套第二层重试。

    try:
        client = OpenAI(**kwargs, max_retries=0)
    except Exception:
        if raw is not None:
            raw.close()
        raise
    if raw is None:
        instrument_client(client._client)
    return client


def chat_completion_text(
    client,
    *,
    model,
    messages,
    temperature=None,
    max_tokens=None,
    top_p=None,
):
    """以流式发起 chat/completions 并聚合为完整文本返回（非流式语义的兼容封装）。

    背景：部分服务商端点（如 CodeBuddy）仅支持流式请求，非流式直接 400
    （code 11101 "Non-stream chat request is currently not supported"）。
    所有「要完整结果、不需要逐字渲染」的调用方（提示词增强 / 会话压缩 /
    标题摘要）统一走本函数，天然兼容仅流式端点。

    说明：
    - 聚合在调用方线程内同步完成（这些调用本就在后台线程执行）。
    - 只聚合 delta.content；思考内容（reasoning / <think>）由调用方按需过滤，
      与原非流式行为一致。
    - 异常透传 openai 异常族（HTTP 错误在拿 Stream 时抛出，断流在迭代时抛出），
      可直接被 create_api_call_with_retry 的重试判定识别。
    """
    kwargs = {"model": model, "messages": messages, "stream": True}
    if temperature is not None:
        kwargs["temperature"] = temperature
    if max_tokens is not None:
        kwargs["max_tokens"] = max_tokens
    if top_p is not None:
        kwargs["top_p"] = top_p

    from ..dependencies import request_control
    from ..dependencies import stream_sink

    control = request_control.current_request()
    if control:
        control.claim()
    parts = []
    finish_reason = None
    with client.chat.completions.create(**kwargs) as stream:
        for chunk in stream:
            # usage 可在结束标记之后到达，不能覆盖已取得的 finish_reason。
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            if choice.delta and choice.delta.content:
                parts.append(choice.delta.content)
            if choice.finish_reason:
                finish_reason = choice.finish_reason
    if control:
        control.remaining()
    # 即使已有可解析的 JSON，截断和过滤结果也不能用于自动审核或插件代答。
    if finish_reason != "stop":
        raise stream_sink.StreamInterruptedError(f"模型未完整返回文本（{finish_reason or '缺少结束标记'}）")
    return "".join(parts)
