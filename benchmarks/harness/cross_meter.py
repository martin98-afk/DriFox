"""由 DriFox 选定的 DeepSeek V4.1 Flash 模型统一计量，以每次上游回执为准。"""

import json
import os
import secrets
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

from .cross_clients import MODEL

URL = "https://opencode.ai/zen/go/v1/chat/completions"


def collect(rec, chunk):
    if model := chunk.get("model"):
        rec["model"] = model
    for choice in chunk.get("choices", []):
        delta = choice.get("delta") or choice.get("message") or {}
        for call in delta.get("tool_calls", []):
            if name := call.get("function", {}).get("name"):
                rec["calls"].append(name)
        if reason := choice.get("finish_reason"):
            rec["finish"] = reason
    if u := chunk.get("usage"):
        rec.update(
            input=u.get("prompt_tokens"),
            output=u.get("completion_tokens"),
            total=u.get("total_tokens"),
            cached=(u.get("prompt_tokens_details") or {}).get("cached_tokens"),
            reasoning=(u.get("completion_tokens_details") or {}).get("reasoning_tokens"),
        )
    if chunk.get("error"):
        rec["error"] = "upstream"


def handler(records, gate, headers, limit, max_output=32768, messages_api=False):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            path = self.path.partition("?")[0]
            is_messages = messages_api and path == "/v1/messages"
            authorized = self.headers.get("Authorization") == "Bearer " + gate
            if is_messages:
                authorized = authorized or self.headers.get("x-api-key") == gate
            if not authorized or (not is_messages and path not in ("/v1/chat/completions", "/v1/responses")):
                self.send_error(403)
                return
            if len(records) >= limit or any(r.get("rejected") for r in records):
                self.send_error(400)
                return
            rec = {"start": time.monotonic(), "calls": []}
            records.append(rec)
            started = False
            try:
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                if self.headers.get("Content-Encoding") == "zstd":
                    from compression import zstd

                    raw = zstd.decompress(raw)
                body: dict = json.loads(raw)
                if (
                    body.get("model") != MODEL
                    or gate.encode() in raw
                    or headers["Authorization"].split()[-1].encode() in raw
                ):
                    raise ValueError("unexpected payload")
                bridge = None
                if is_messages:
                    from .long_messages import MessagesBridge

                    bridge = MessagesBridge(self.wfile)
                    body = bridge.translate(body)
                if path == "/v1/responses":
                    from .cross_bridge import Bridge

                    bridge = Bridge(self.wfile)
                    body = bridge.translate(body)
                rec["tools"] = len(body.get("tools") or [])
                rec["stream"] = body.get("stream", False)
                rec["requested_limit"] = body.get("max_tokens")
                rec["thinking"] = (body.get("thinking") or {}).get("type")
                for k in (
                    "temperature",
                    "top_p",
                    "reasoning_effort",
                    "thinking",
                    "max_completion_tokens",
                    "enable_thinking",
                ):
                    body.pop(k, None)
                body["max_tokens"] = max_output
                rec["upstream_limit"] = body["max_tokens"]
                if rec["stream"]:
                    body["stream_options"] = {"include_usage": True}
                with httpx.stream("POST", URL, headers=headers, json=body, timeout=100, trust_env=False) as res:
                    rec["http"] = res.status_code
                    if not res.is_success:
                        rec["rejected"] = True
                        self.send_error(res.status_code)
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", res.headers.get("Content-Type", "text/event-stream"))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    started = True
                    if not rec["stream"]:
                        content = res.read()
                        collect(rec, json.loads(content))
                        self.wfile.write(content)
                        return
                    tick = time.monotonic()
                    for line in res.iter_lines():
                        if bridge and time.monotonic() - tick > 10:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                            tick = time.monotonic()
                        if line.startswith("data:") and line[5:].strip().startswith("{"):
                            chunk = json.loads(line[5:])
                            collect(rec, chunk)
                            if bridge:
                                bridge.feed(chunk)
                        if not bridge:
                            self.wfile.write((line + "\n").encode())
                            if not line:
                                self.wfile.flush()
                    if bridge:
                        bridge.finish(rec)
            except Exception as exc:
                rec["error"] = type(exc).__name__
                if not started:
                    self.send_error(400)
            finally:
                rec["end"] = time.monotonic()
                print("request", len(records), rec, flush=True)

    return Handler


@contextmanager
def meter(records, limit=28, *, max_output=32768, messages_api=False):
    key = os.environ.get("OPENCODE_API_KEY")
    if not key:
        raise RuntimeError("缺少 OPENCODE_API_KEY")
    headers = {"Authorization": "Bearer " + key, "x-opencode-session": secrets.token_hex(16)}
    gate = secrets.token_urlsafe(27)
    request_handler = handler(records, gate, headers, limit, max_output, messages_api)
    with ThreadingHTTPServer(("127.0.0.1", 0), request_handler) as srv:
        thread = threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{srv.server_port}/v1", gate
        finally:
            srv.shutdown()
            thread.join()
