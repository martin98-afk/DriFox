"""每轮传输资源与线路能力。只在实际模型请求中启用，不参与 UI 预览或摘要。"""

from __future__ import annotations

import hashlib
import time
from urllib.parse import urlsplit

import httpx
from loguru import logger

from ..contracts.request_control import current_request
from .response_socket import ResponsesSocket

_CODEX = "https://chatgpt.com/backend-api/codex"
_OPENAI = "https://api.openai.com/v1"


def _settings():
    from ..dependencies import plugin_config_store

    defaults = dict(
        responses_websocket=True,
        websocket_hosts="",
        gzip_hosts="",
        image_files=False,
        image_kib=0,
        warm_connections=True,
        draft_preconnect=True,
        responses_prewarm=False,
        prompt_cache_hosts="",
        codex_followup=True,
        smart_batch_images=True,
    )
    try:
        store = plugin_config_store.PluginConfigStore()
        values = store.effective_values("model_backend")
        # 插件发现尚未注册 schema 时沿用逐项读取，保留已有配置和调用方的默认值。
        if defaults.keys() <= values.keys():
            return {key: values[key] for key in defaults}
        return {key: store.get("model_backend", key, value) for key, value in defaults.items()}
    except Exception as exc:
        logger.debug("[ModelTransport] 使用默认配置 {}", type(exc).__name__)
        return defaults


def _allowed(base, hosts):
    url = urlsplit(base)
    return bool(
        url.scheme == "https" and url.hostname and url.hostname in {s.strip().lower() for s in hosts.split(",")}
    )


class TurnTransport:
    def __init__(self, settings=None):
        self.settings = settings if settings is not None else _settings()
        self.ws = ResponsesSocket()
        self.request_protocol = ""
        self.scope = None
        self.files = None
        self.negotiated = None
        self.compression_disabled = False
        self.files_disabled = False
        self.cache_key = None
        self.cache_rejected = False

    def close(self):
        self.ws.close()
        self.files = None

    def bind(self, control, config, protocol, headers, client):
        base = str(config.get("API_URL") or "").strip().rstrip("/")
        auth = httpx.Headers(headers or {})
        key = str(config.get("API_KEY") or "").strip()
        if key and "authorization" not in auth:
            auth["authorization"] = "Bearer " + key
        scope = (
            base,
            protocol,
            config.get("模型名称"),
            id(client),
            hashlib.sha256(repr(sorted(auth.multi_items())).encode()).digest(),
        )
        if self.scope != scope:
            self.close()
            self.ws.retry_after = 0
            self.compression_disabled = self.files_disabled = False
            self.negotiated = None
            self.scope = scope
        control.transport_session = self
        control.encoding = ""
        if not self.compression_disabled:
            if base == _CODEX and protocol == "openai_responses":
                control.encoding = "zstd"
            elif _allowed(base, self.settings["gzip_hosts"]):
                control.encoding = "gzip"
        self.ws_url = ""
        if (
            protocol == "openai_responses"
            and self.settings["responses_websocket"]
            and (base in (_OPENAI, _CODEX) or _allowed(base, self.settings["websocket_hosts"]))
            and not urlsplit(base).query
            and not urlsplit(base).fragment
        ):
            self.ws_url = "wss" + base[5:] + "/responses"
            if base == _CODEX:
                auth.pop("openai-beta", None)
            self.headers = auth
        if client is not None and self.settings["image_files"] and not self.files_disabled and self.files is None and key:
            from .image_files import ImageFiles

            self.files = ImageFiles.for_route(base, protocol, key, auth, config.get("模型名称"), client)

    def select_cache_key(self, session_id, config):
        # 仅显式启用的 HTTPS 端点。沿用已有路由，避免升级时改变存量会话的缓存分桶。
        base, protocol, model = self.scope[:3]
        self.cache_key = None
        if (
            session_id and protocol in ("openai_chat", "openai_responses")
            and "prompt_cache_key" not in config and not self.cache_rejected
            and _allowed(base, self.settings.get("prompt_cache_hosts", ""))
        ):
            material = repr((base, model, session_id)).encode()
            self.cache_key = "df-" + hashlib.sha256(material).hexdigest()[:40]

    def key_rejected(self, status, detail):
        return bool(self.cache_key and status in (400, 422) and "prompt_cache_key" in str(detail).lower())

    def release_socket(self):
        ws, self.ws = self.ws, ResponsesSocket()
        ws.end_turn(self.scope and self.scope[0] == _CODEX and self.settings.get("codex_followup", True))
        return ws

    def can_prewarm(self):
        return self.ws_url and self.scope[0] in (_OPENAI, _CODEX) and self.settings.get("responses_prewarm")

    def observe_encoding(self, url, advertised):
        # RFC 9110 §12.5.3，仅采信同一资源显式声明的请求编码。忽略通配符、带权配置。
        self.negotiated = None
        if url.scheme == "https" and not self.compression_disabled:
            supported = {token.strip().lower() for token in advertised.split(",")}
            for encoding in ("zstd", "gzip"):
                if encoding in supported:
                    self.negotiated = (url, encoding)
                    break

    def request_encoding(self, url):
        if self.negotiated and self.negotiated[0] == url and not self.compression_disabled:
            return self.negotiated[1]
        return ""

    def responses(self, kwargs, control, observe):
        if not self.ws_url:
            return None
        body = {k: v for k, v in kwargs.items() if k not in ("extra_headers", "timeout", "stream", "background")}
        return self.ws.open_stream(self.ws_url, self.headers, body, control, observe)

    def prepare_images(self, messages, control):
        if not self.files or self.files_disabled:
            return messages
        return self.files.project(messages, control)

    def file_rejected(self, status, detail):
        if not (self.files and self.files.used and status in (400, 404, 422)):
            return False
        detail = str(detail).lower()
        return any(marker in detail for marker in ("file_id", "file id", "file not found", "invalid_file"))

    def downgrade(self, error, control):
        status = getattr(error, "status_code", None)
        if self.key_rejected(status, error):
            self.cache_rejected = True
            self.cache_key = None
            self.ws.close()
            return True
        if control.metrics.get("encoding") and status == 415:
            self.compression_disabled = True
            return True
        if self.file_rejected(status, error):
            self.files_disabled = True
            self.files = None
            self.ws.close()
            return True
        return False

    def fit_images(self, messages):
        """按单条消息判断多图负载，后续追加消息不会改变历史前缀。"""
        limit = int(self.settings.get("image_kib") or 0) * 1024
        auto = self.request_protocol == "openai_chat" and self.settings.get("smart_batch_images", True)
        if limit <= 0 and not auto:
            return messages
        from ..dependencies import image_utils

        started = time.monotonic()
        count = before = saved = 0
        for message in messages:
            parts = message.get("content")
            if not isinstance(parts, list):
                continue
            if limit <= 0 and message.get("role") != "user":
                continue
            images = []
            for i, block in enumerate(parts):
                if not isinstance(block, dict) or block.get("type") not in ("image_url", "input_image"):
                    continue
                image = block.get("image_url")
                uri = image.get("url") if isinstance(image, dict) else image
                if isinstance(uri, str) and uri.startswith("data:image/"):
                    images.append((i, block, image, uri))
            size = sum(len(entry[3]) for entry in images)
            count += len(images)
            before += size
            if limit <= 0 and (len(images) < 2 or size < 1024 * 1024):
                continue
            for i, block, image, uri in images:
                if limit > 0:
                    if len(uri) <= limit:
                        continue
                    small = image_utils.compress_data_uri(uri, limit)
                elif block.get("detail") in ("high", "original") or (
                    isinstance(image, dict) and image.get("detail") in ("high", "original")
                ):
                    continue
                else:
                    small = image_utils.compact_batch_image(uri)
                if len(small) < len(uri):
                    saved += len(uri) - len(small)
                    parts[i] = dict(block, image_url=dict(image, url=small) if isinstance(image, dict) else small)
        # 记录发送副本上的内嵌图大小，不记录图片、文件名或路径。实际 HTTP 体积单独统计。
        if count and (control := current_request()):
            control.image_stats = dict(
                count=count,
                before_bytes=before,
                after_bytes=before - saved,
                elapsed_ms=round((time.monotonic() - started) * 1000, 1),
            )
        return messages
