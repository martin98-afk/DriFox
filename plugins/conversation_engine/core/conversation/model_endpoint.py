"""短期模型连接。协议编码、流解析和续轮完全由内核处理，密钥仅由宿主添加。"""

import hmac
import json
import secrets
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx


@contextmanager
def model_endpoint(config):
    from ...registries.model_adapter_registry import ModelAdapterRegistry

    model = str(config.get("模型名称") or config.get("model") or "")
    endpoint = str(config.get("API_URL") or "").rstrip("/")
    if not model or not endpoint.startswith(("http://", "https://")):
        raise ValueError("当前内核需要已配置 API 地址的模型")
    adapter = ModelAdapterRegistry.get_instance().resolve(config)
    flags = adapter.protocol_flags(config) if adapter else None
    responses = bool(getattr(flags, "use_responses_api", False) or config.get("use_responses_api"))
    path = "/responses" if responses else "/chat/completions"
    if endpoint.endswith(path):
        endpoint = endpoint[: -len(path)]
    if config.get("认证方式", "bearer") not in ("bearer", "", None):
        raise ValueError("此内核连接目前仅支持 OpenAI 兼容的 Bearer 认证")
    token = secrets.token_urlsafe(32)
    key = str(config.get("API_KEY") or "")
    closed = threading.Event()

    class Relay(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if (
                closed.is_set()
                or self.path != path
                or not hmac.compare_digest(self.headers.get("Authorization", "").encode(), ("Bearer " + token).encode())
            ):
                self.send_error(403)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 128 * 1024 * 1024:
                    raise ValueError()
                data = self.rfile.read(size)
                if json.loads(data).get("model") != model or closed.is_set():
                    raise ValueError()
            except ValueError, AttributeError:
                self.send_error(400)
                return
            headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
            if key:
                headers["Authorization"] = "Bearer " + key
            started = False
            try:
                with httpx.stream(
                    "POST",
                    endpoint + path,
                    content=data,
                    headers=headers,
                    timeout=httpx.Timeout(180, connect=15),
                    follow_redirects=False,
                ) as response:
                    self.send_response(response.status_code)
                    self.send_header("Content-Type", response.headers.get("Content-Type", "application/json"))
                    self.end_headers()
                    started = True
                    if not response.is_success:
                        self.wfile.write(
                            json.dumps({"error": {"message": f"Model HTTP {response.status_code}"}}).encode()
                        )
                        return
                    for chunk in response.iter_bytes():
                        if closed.is_set():
                            break
                        self.wfile.write(chunk)
            except OSError, httpx.HTTPError:
                if not started:
                    self.send_error(502)

    with ThreadingHTTPServer(("127.0.0.1", 0), Relay) as server:
        server.timeout = 0.1

        def serve():
            while not closed.is_set():
                server.handle_request()

        thread = threading.Thread(target=serve, name="model-connection", daemon=True)
        thread.start()
        try:
            yield dict(
                id=model,
                base_url=f"http://127.0.0.1:{server.server_port}",
                token=token,
                api="openai-responses" if responses else "openai-completions",
                context_window=int(config.get("上下文长度") or 128000),
                max_tokens=int(config.get("max_tokens") or 8192),
            )
        finally:
            closed.set()
            thread.join(timeout=1)
