"""每个任务独占的 Responses 连接。仅保存请求指纹，不常驻历史图片和工具结果。"""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any

import orjson

from ..contracts.request_control import RequestControl, ResponseTimeout
from ..contracts.stream_sink import StreamInterruptedError


class _OptionalFieldRejected(StreamInterruptedError):
    """首帧确认拒绝本轮的可选字段，交给两种通道共用的降级逻辑。"""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status_code = status


def _digest(obj):
    return hashlib.sha256(orjson.dumps(obj)).digest()


def _item_digest(item):
    # 工具参数在本地可能经过解析再序列化，只规范化 JSON 格式，保留字段顺序。
    if item.get("type") == "function_call" and isinstance(item.get("arguments"), str):
        try:
            item = dict(item, arguments=json.dumps(json.loads(item["arguments"]), ensure_ascii=False))
        except ValueError:
            pass
    return _digest(item)


def _output_items(output):
    """匹配 OpenAI 序列化器回放的可见项。遇到未知输出时禁用本次续接。"""
    items = []
    for item in output:
        kind = item.get("type")
        if kind == "reasoning":
            continue
        if kind == "function_call":
            items.append({key: item[key] for key in ("type", "call_id", "name", "arguments")})
        elif kind == "message" and item.get("role") == "assistant":
            parts = item["content"]
            if not all(p.get("type") == "output_text" for p in parts):
                return None
            text = "".join(p["text"] for p in parts)
            if text:
                items.append(
                    {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}
                )
        else:
            return None
    return items


def _is_final_answer(output):
    # 调用方已校验至少一个可回放项。只接受可选的推理过程和一条完整的最终回答。
    last = output[-1]
    return (
        last.get("type") == "message"
        and last.get("status", "completed") == "completed"
        and last.get("phase") in (None, "final_answer")
        and all(item.get("type") == "reasoning" for item in output[:-1])
    )


def _connect(url, headers, timeout):
    from websockets.sync.client import connect

    return connect(
        url,
        additional_headers=headers,
        open_timeout=timeout,
        close_timeout=1,
        max_size=64 * 1024 * 1024,
        compression=None,
        ping_interval=20,
        ping_timeout=30,
    )


class ResponsesSocket:
    idle_seconds = 300
    lifetime_seconds = 2700

    def __init__(self):
        self.socket: Any = None
        self.opened = self.used = self.retry_after = 0.0
        self.clear_prefix()

    def clear_prefix(self):
        self.response_id = self.properties = None
        self.baseline = ()
        self.final_answer = False
        self.followup = False

    def end_turn(self, allow_followup):
        # 只允许在原连接上续接完整回答，不保留预热、待执行工具或超长历史的引用。
        if allow_followup and self.final_answer and self.response_id and len(self.baseline) <= 4096:
            self.followup = True
        else:
            self.clear_prefix()

    def close(self):
        socket, self.socket = self.socket, None
        self.clear_prefix()
        if socket is not None:
            try:
                socket.close()
            except Exception:
                # 关闭已断开的连接不应覆盖原始错误。
                pass

    def _open(self, url, headers, control):
        now = time.monotonic()
        if now < self.retry_after:
            return False
        if self.socket is not None:
            if (
                now - self.used < self.idle_seconds
                and now - self.opened < self.lifetime_seconds
                and self.socket.close_code is None
            ):
                return True
            self.close()
        try:
            self.socket = _connect(url, headers, min(control.remaining(), 10))
        except ImportError, OSError, ValueError:
            self.retry_after = time.monotonic() + 120
            return False
        except Exception as exc:
            # HTTP 升级失败尚未发送推理请求，原 HTTP 通道负责鉴权与错误分类。
            if not type(exc).__module__.startswith("websockets"):
                raise
            self.retry_after = time.monotonic() + 120
            return False
        self.opened = self.used = time.monotonic()
        return True

    def prewarm(self, options, control):
        """仅允许空输入、零生成。协议拒绝或输出异常时放弃这条连接。"""
        try:
            with control.activate():
                payload = dict(options, type="response.create", generate=False, input=[])
                with control.blocking_io(self.socket.socket, None):
                    self.socket.send(orjson.dumps(payload), text=True)
                for _ in range(24):
                    event = self._recv(control)
                    if event.get("type") == "response.completed":
                        response = event.get("response") or {}
                        if (
                            response.get("id") and response.get("status", "completed") == "completed"
                            and not response.get("output") and not response.get("error")
                        ):
                            self.properties = _digest(options)
                            self.response_id = response["id"]
                            return
                    # 线路可在 completed 前交错发送限流、路由和计时元数据。
                    kind = event.get("type", "")
                    if kind == "error" or (
                        kind.startswith("response.") and kind not in ("response.created", "response.in_progress")
                    ):
                        break
        except Exception:
            pass
        self.close()
        self.retry_after = time.monotonic() + 120

    def open_stream(self, url, headers, body, control: RequestControl, observe):
        start = time.monotonic()
        if not self._open(url, headers, control):
            return None
        connect_ms = round((time.monotonic() - start) * 1000, 1)
        items = body["input"]
        try:
            fingerprints = tuple(map(_item_digest, items))
            properties = _digest({k: v for k, v in body.items() if k != "input"})
        except TypeError:
            # SDK 可自行转换的扩展对象或超长整数，沿用 HTTP 序列化。
            return None
        reason = "initial"
        if self.response_id:
            if properties != self.properties:
                reason = "settings_changed"
            elif fingerprints[: len(self.baseline)] != self.baseline:
                reason = "prefix_changed"
            elif len(fingerprints) > len(self.baseline):
                next_item = items[len(self.baseline)]
                if self.followup and next_item.get("role") != "user":
                    reason = "not_followup"
                else:
                    reason = "delta"
            else:
                reason = "unchanged"
        self.followup = self.final_answer = False
        for _ in range(2):
            payload = dict(body, type="response.create")
            if reason == "delta":
                payload.update(previous_response_id=self.response_id, input=items[len(self.baseline) :])
            request = orjson.dumps(payload)
            control.claim()
            if observe:
                observe()
            control.metrics.update(
                channel="websocket",
                connect_ms=connect_ms,
                mode=reason,
                request_bytes=len(request),
                input_items=len(payload["input"]),
                total_items=len(items),
            )
            try:
                with control.blocking_io(self.socket.socket, None):
                    control.mark("upload_start_ms")
                    self.socket.send(request, text=True)
                    control.mark("upload_end_ms")
                try:
                    first = self._recv(control)
                except StreamInterruptedError as exc:
                    # 仅首个事件前，且服务端明确拒收超大帧时才可回退，不能猜测断线是否已执行。
                    peer = getattr(exc.__cause__, "rcvd", None)
                    if getattr(peer, "code", None) == 1009 and control.sent < control.limit:
                        self.close()
                        return None
                    raise
                control.mark("first_event_ms")
                error = first.get("error") or (first.get("response") or {}).get("error") or first
                code = error.get("code") if isinstance(error, dict) else None
                if first.get("type") in ("error", "response.failed") and control.sent < control.limit:
                    if reason == "delta" and code in ("previous_response_not_found", "previous_response_id_not_found"):
                        self.response_id = None
                        reason = "missing_previous"
                        continue
                    # 仅首帧明确拒绝可选字段时交给本轮统一降级。已开始生成的流绝不补发。
                    status = first.get("status")
                    session = control.transport_session
                    if session and isinstance(error, dict):
                        detail = f"模型响应失败: {error.get('message', '')}" + (f" ({code})" if code else "")
                        if session.file_rejected(status, detail) or session.key_rejected(status, detail):
                            raise _OptionalFieldRejected(status, detail)
                    if code in ("websocket_connection_limit_reached", "websocket_unsupported"):
                        self.close()
                        self.retry_after = time.monotonic() + 120
                        return None
                control.response_started = True
                return _SocketEvents(self, first, control, properties, fingerprints)
            except BaseException:
                self.close()
                raise
        raise StreamInterruptedError("无法恢复 Responses 增量请求")

    def _recv(self, control):
        from websockets.exceptions import ConnectionClosed

        try:
            with control.blocking_io(self.socket.socket, 180) as timeout:
                event = orjson.loads(self.socket.recv(timeout=timeout, decode=False))
            if not isinstance(event, dict):
                raise StreamInterruptedError("Responses WebSocket 事件格式无效")
            return event
        except TimeoutError as exc:
            raise ResponseTimeout("等待 WebSocket 返回超时，未重复提交请求") from exc
        except ConnectionClosed as exc:
            self.retry_after = time.monotonic() + 120
            raise StreamInterruptedError("Responses WebSocket 连接中断") from exc


class _SocketEvents:
    def __init__(self, owner, first, control, properties, fingerprints):
        self.owner = owner
        self._socket = owner.socket.socket
        self.first = first
        self.control = control
        self.properties = properties
        self.fingerprints = fingerprints
        self.finished = False

    def __iter__(self):
        event = self.first
        while True:
            kind = event.get("type")
            if kind == "response.completed":
                response = event.get("response") or {}
                self.owner.clear_prefix()
                if (
                    response.get("id") and response.get("output")
                    and response.get("status", "completed") == "completed" and not response.get("error")
                ):
                    try:
                        items = _output_items(response["output"])
                        if items:
                            self.owner.baseline = self.fingerprints + tuple(map(_item_digest, items))
                            self.owner.properties = self.properties
                            self.owner.response_id = response["id"]
                            self.owner.final_answer = _is_final_answer(response["output"])
                    except KeyError, TypeError, AttributeError, ValueError:
                        pass
                self.owner.used = time.monotonic()
                self.finished = True
                yield event
                return
            yield event
            if kind in ("error", "response.failed", "response.incomplete", "response.cancelled"):
                return
            event = self.owner._recv(self.control)

    def close(self):
        if not self.finished or self.control.cancelled():
            self.owner.close()
