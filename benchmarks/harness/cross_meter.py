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
COMMAND_URL = "https://api.commandcode.ai/provider/v1/chat/completions"
COMMAND_MODEL = f"deepseek/{MODEL}"


MESSAGES_URL = URL.removesuffix("chat/completions") + "messages"


def collect_messages(rec, chunk):
    """原生 Messages 流的输入量分为普通、读缓存、建缓存三栏。"""
    msg = chunk.get("message", chunk)
    if "model" in msg:
        rec["model"] = msg["model"]
    block = chunk.get("content_block", {})
    if block.get("type") == "tool_use":
        rec["calls"].append(block["name"])
    stop = chunk.get("delta", {}).get("stop_reason") or msg.get("stop_reason")
    if stop:
        rec["finish"] = {"end_turn": "stop", "tool_use": "tool_calls", "max_tokens": "length"}.get(stop, stop)
    if usage := msg.get("usage"):
        count = usage.get("opencode", {}).get("tokens", {})
        cached = usage.get("cache_read_input_tokens", 0)
        entered = usage.get("input_tokens", 0) + cached + usage.get("cache_creation_input_tokens", 0)
        output = usage.get("output_tokens", 0)
        rec.update(
            input=entered, output=output, total=entered + output, cached=cached, reasoning=count.get("reasoning")
        )
    if chunk.get("type") == "error":
        rec["error"] = "upstream"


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


def collect_command(rec, chunk):
    """核对线路返回的完整模型名，保存原值，计量使用统一的模型 ID。"""
    collect(rec, chunk)
    if raw := chunk.get("model"):
        rec["upstream_model"] = raw
        if raw != COMMAND_MODEL:
            rec["error"] = "UnexpectedModel"
        else:
            rec["model"] = MODEL


def handler(records, gate, headers, limit, max_output=32768, messages_api=False, *, command_code=False, client=None):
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
                gather = collect_messages if is_messages else collect
                upstream_url = MESSAGES_URL if is_messages else URL
                auth = headers
                if is_messages and command_code:
                    from .messages_bridge import MessagesBridge

                    rec["protocol"] = "messages"
                    bridge = MessagesBridge(self.wfile)
                    body = bridge.translate(body)
                elif is_messages:
                    auth = {
                        "x-api-key": headers["Authorization"].split()[-1],
                        "x-opencode-session": headers["x-opencode-session"],
                        "anthropic-version": "2023-06-01",
                    }
                    rec["protocol"] = "messages"
                if path == "/v1/responses":
                    from .cross_bridge import Bridge

                    rec["protocol"] = "responses"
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
                if rec["stream"] and not is_messages:
                    body["stream_options"] = {"include_usage": True}
                if command_code:
                    body["model"] = COMMAND_MODEL
                    upstream_url = COMMAND_URL
                    gather = collect_command
                request = (
                    client.stream("POST", upstream_url, headers=auth, json=body)
                    if client is not None
                    else httpx.stream("POST", upstream_url, headers=auth, json=body, timeout=100, trust_env=False)
                )
                with request as res:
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
                        gather(rec, json.loads(content))
                        self.wfile.write(content)
                        return
                    tick = time.monotonic()
                    for line in res.iter_lines():
                        if bridge and bridge.sequence and time.monotonic() - tick > 10:
                            if is_messages:
                                bridge.event("ping")
                            else:
                                bridge.event(
                                    "response.in_progress",
                                    response=dict(id=bridge.rid, status="in_progress", model=MODEL, output=[]),
                                )
                            tick = time.monotonic()
                        if line.startswith("data:") and line[5:].strip().startswith("{"):
                            chunk = json.loads(line[5:])
                            gather(rec, chunk)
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
def meter(records, limit=28, *, max_output=32768, messages_api=False, command_code=False, client=None):
    var = "COMMAND_CODE_API_KEY" if command_code else "OPENCODE_API_KEY"
    key = os.environ.get(var)
    if not key:
        raise RuntimeError(f"缺少 {var}")
    headers = {"Authorization": "Bearer " + key, "x-opencode-session": secrets.token_hex(16)}
    gate = secrets.token_urlsafe(27)
    request_handler = handler(
        records, gate, headers, limit, max_output, messages_api, command_code=command_code, client=client
    )
    with ThreadingHTTPServer(("127.0.0.1", 0), request_handler) as srv:
        thread = threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{srv.server_port}/v1", gate
        finally:
            srv.shutdown()
            thread.join()
