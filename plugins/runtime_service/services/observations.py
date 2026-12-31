"""按消息轮次记录公共端口的计数。只存数值和运行时标识，不持有消息、授权或驱动。"""

from collections import OrderedDict
from collections.abc import Callable
from copy import deepcopy
from hashlib import sha256
from threading import RLock
from time import monotonic
from typing import Any

import orjson
from drifox_zero.capabilities.references import RemoteCall
from loguru import logger

from ..bindings import operation


def _key(value):
    if not isinstance(value, str) or not 0 < len(value) <= 512:
        raise ValueError("需要有效的会话和消息轮次 ID")
    return sha256(value.encode()).hexdigest()


def _positive(value):
    return value if type(value) in (float, int) and 0 < value < 2**53 else 0


def _estimate(reply):
    size = sum(
        len(part.encode("utf-8", "replace"))
        for part in (reply.get("text"), reply.get("reasoning"))
        if isinstance(part, str)
    )
    for call in reply.get("calls") or ():
        try:
            size += len(orjson.dumps({"name": call["name"], "arguments": call["arguments"]}))
        except KeyError, TypeError:
            continue
    return (size + 3) // 4


def _empty(driver) -> dict[str, Any]:
    return dict(
        runtime_id=driver.id,
        runtime_label=driver.label,
        status="running",
        elapsed_ms=0,
        revision=0,
        context=dict(
            sends=0,
            results_at_send=0,
            prior_output_tokens=0,
            last_request_tokens=0,
            limit=0,
            output_tokens=0,
            timed_tokens=0,
            generation_ms=0,
            ttft_ms=0,
            input_is_estimate=False,
            output_is_estimate=False,
        ),
        evidence=dict(results=0, failed=0),
        permissions=dict(requested=0),
    )


class Turn:
    def __init__(self, store, key, driver, temporary):
        self.store, self.key, self.temporary = store, key, temporary
        self.started = monotonic()
        self.row = _empty(driver)
        self.pending = {}
        self.supplement: Callable[[], dict | None] | None = None
        self.lock = RLock()

    def snapshot(self):
        with self.lock:
            data = deepcopy(self.row)
            if data["status"] == "running":
                data["elapsed_ms"] = round((monotonic() - self.started) * 1000)
            return data

    def request(self, estimated_input=0, limit=0):
        with self.lock:
            ctx = self.row["context"]
            self.row["revision"] += 1
            self.pending = {}
            ctx.update(
                sends=ctx["sends"] + 1,
                results_at_send=self.row["evidence"]["results"],
                prior_output_tokens=ctx["output_tokens"],
                last_request_tokens=_positive(estimated_input),
                input_is_estimate=True,
                limit=_positive(limit),
            )
        self.store.publish(self)

    def reply(self, result):
        # 部分驱动重建 assistant 事件，只在两次回调之间保存模型端的数字。
        with self.lock:
            self.pending = {k: _positive(result.get(k)) for k in ("elapsed_ms", "ttft_ms", "limit")}
            usage = result.get("usage") or {}
            for key in ("prompt_tokens", "completion_tokens"):
                self.pending[key] = _positive(usage.get(key))
            if not self.pending["completion_tokens"]:
                self.pending["estimated_output"] = result["estimated_output"] = _estimate(result)

    def assistant(self, event):
        with self.lock:
            ctx = self.row["context"]
            self.row["revision"] += 1
            reply, self.pending = self.pending, {}
            if not reply:
                # 使用自有推理的驱动可以直接上报标准 assistant 事件。
                ctx.update(
                    sends=ctx["sends"] + 1,
                    results_at_send=self.row["evidence"]["results"],
                    prior_output_tokens=ctx["output_tokens"],
                    last_request_tokens=0,
                )
            usage = event.get("usage") or {}
            prompt = _positive(usage.get("prompt_tokens")) or reply.get("prompt_tokens")
            output = _positive(usage.get("completion_tokens")) or reply.get("completion_tokens")
            estimate = _positive(event.get("estimated_input")) or ctx["last_request_tokens"]
            ctx["last_request_tokens"] = prompt or estimate
            ctx["input_is_estimate"] = not prompt
            ctx["limit"] = _positive(event.get("limit")) or reply.get("limit") or ctx["limit"]
            if prompt or output:
                event["usage"] = dict(usage, prompt_tokens=prompt or 0, completion_tokens=output or 0)
            if not prompt and estimate:
                event["estimated_input"] = estimate
            if ctx["limit"]:
                event["limit"] = ctx["limit"]
            if not output:
                output = _positive(event.get("estimated_output")) or reply.get("estimated_output") or _estimate(event)
                if output:
                    ctx["output_is_estimate"] = True
                    event["estimated_output"] = output
            ctx["output_tokens"] += output
            elapsed = _positive(event.get("elapsed_ms")) or reply.get("elapsed_ms", 0)
            first = _positive(event.get("ttft_ms")) or reply.get("ttft_ms", 0)
            ctx["ttft_ms"] = ctx["ttft_ms"] or first
            if output and 0 < first < elapsed:
                ctx["timed_tokens"] += output
                ctx["generation_ms"] += elapsed - first
        self.store.publish(self)

    def permission(self):
        with self.lock:
            self.row["revision"] += 1
            self.row["permissions"]["requested"] += 1
        self.store.publish(self)

    def result(self, ok):
        with self.lock:
            self.row["revision"] += 1
            self.row["evidence"]["results"] += 1
            self.row["evidence"]["failed"] += int(not ok)
        self.store.publish(self)

    def finish(self, status):
        # 只向本轮绑定的驱动读取自有推理/工具的额外计数。旧回合不跟随当前选择。
        read, self.supplement = self.supplement, None
        extra = read() if read else None
        with self.lock:
            if self.row["status"] != "running":
                return
            if extra:
                for group in ("context", "permissions", "evidence"):
                    for key, value in extra[group].items():
                        if not self.row[group][key] and value:
                            self.row[group][key] = value
            self.row["elapsed_ms"] = round((monotonic() - self.started) * 1000)
            self.row["status"] = status
            self.row["revision"] += 1
        self.store.finish(self)


class Observations:
    def __init__(self, archive=None):
        self._archive = archive or operation("runtime.metrics_archive")
        self.lock = RLock()
        self.active = {}
        self.recent = OrderedDict()
        self.listeners = {}

    def begin(self, driver, config):
        sid = config.get("session_id")
        tid = config.get("message_turn_id") or config.get("turn_id")
        if not sid or not tid:
            return None
        try:
            key = _key(sid), _key(tid)
        except ValueError, TypeError:
            return None
        turn = Turn(self, key, driver, config.get("temporary", False))
        reader = getattr(driver, "get_turn_metrics", None)
        if callable(reader):
            turn.supplement = lambda: _projection(driver, reader, sid, tid)
        with self.lock:
            self.active[key] = turn
            self.recent.pop(key, None)
        self.publish(turn)
        return turn

    def finish(self, turn):
        row = turn.snapshot()
        with self.lock:
            if self.active.get(turn.key) is not turn:
                return
            del self.active[turn.key]
            self.recent[turn.key] = row
            if len(self.recent) > 256:
                self.recent.popitem(last=False)
        self.publish(turn)
        if not turn.temporary:
            try:
                self._archive(*turn.key, save=row)
            except Exception:
                logger.warning("统计存储服务不可用，保留最近轮次的内存记录")

    def _read_archive(self, *key):
        try:
            return self._archive(*key)
        except Exception:
            logger.warning("统计存储服务不可用，仅读取内存记录")
            return {}

    def metrics(self, session_id, turn_id):
        key = _key(session_id), _key(turn_id)
        with self.lock:
            if turn := self.active.get(key):
                return turn.snapshot()
            if row := self.recent.get(key):
                return deepcopy(row)
        if row := self._read_archive(*key).get(key[1]):
            return row
        return _provider_metrics(session_id, turn_id)

    def describe(self, session_id, turn_id):
        if row := self.metrics(session_id, turn_id):
            return {k: row[k] for k in ("runtime_id", "runtime_label", "status")}

    def session(self, session_id):
        sid = _key(session_id)
        rows = self._read_archive(sid)
        with self.lock:
            rows.update({k: r for (s, k), r in self.recent.items() if s == sid})
            rows.update({k: t.snapshot() for (s, k), t in self.active.items() if s == sid})
        result: dict[str, Any] = dict(
            turns=len(rows),
            runtime_ids=sorted({r["runtime_id"] for r in rows.values()}),
            running=0,
            output_tokens=0,
            output_is_estimate=False,
            sends=0,
            tools=0,
            failed_tools=0,
            approvals=0,
        )
        for row in rows.values():
            result["running"] += int(row["status"] == "running")
            result["output_tokens"] += row["context"]["output_tokens"]
            result["output_is_estimate"] |= row["context"]["output_is_estimate"]
            result["sends"] += row["context"]["sends"]
            result["tools"] += row["evidence"]["results"]
            result["failed_tools"] += row["evidence"]["failed"]
            result["approvals"] += row["permissions"]["requested"]
        return result

    def subscription(self, host, ctx):
        def subscribe(session_id, turn_id, callback: Callable):
            key = _key(session_id), _key(turn_id)
            if not callable(callback):
                raise TypeError("需要统计回调")
            token = object()

            def disconnect():
                with self.lock:
                    self.listeners.pop(token, None)

            scope = ctx.scope
            if isinstance(callback, RemoteCall):
                if callback.check:
                    callback.check()
                callback.notify = True
                scope = getattr(callback.check, "scope", None) or scope
            with self.lock:
                self.listeners[token] = (key, callback, disconnect)
                try:
                    stop = scope.on_dispose(disconnect) if scope else disconnect
                    if token in self.listeners:
                        self.listeners[token] = (key, callback, stop)
                    return stop
                except BaseException:
                    disconnect()
                    raise

        return subscribe

    def publish(self, turn):
        with self.lock:
            targets = [item for item in self.listeners.values() if item[0] == turn.key]
        for _, callback, stop in targets:
            try:
                data = turn.snapshot()
                callback(data)
                if data["status"] != "running":
                    stop()
            except Exception:
                stop()


def _projection(driver, reader, session_id, turn_id):
    """只允许标准字段，运行时声明不能改写归属、透传审计正文或授权。"""
    try:
        data = reader(session_id, turn_id)
        if not isinstance(data, dict):
            return None
        row = _empty(driver)
        if data.get("status") in ("running", "completed", "failed", "cancelled"):
            row["status"] = data["status"]
        row["elapsed_ms"] = _positive(data.get("elapsed_ms"))
        for group in ("context", "evidence", "permissions"):
            values = data.get(group) or {}
            for name, default in row[group].items():
                value = values.get(name)
                row[group][name] = value is True if type(default) is bool else _positive(value)
        return row
    except Exception:
        logger.warning("运行时 {} 无法读取统计", driver.id)
        return None


def _provider_metrics(session_id, turn_id):
    """只有明确声明支持旧存档的实现才参与精确回读。"""
    from ..registries.agent_runtime_registry import _available

    for driver in _available().values():
        reader = getattr(driver, "get_archived_turn_metrics", None)
        if callable(reader) and (row := _projection(driver, reader, session_id, turn_id)):
            return row
    return None


observations = Observations()


def register(services):
    services.register("runtime.turn.metrics", lambda host, ctx: observations.metrics)
    services.register("runtime.turn.describe", lambda host, ctx: observations.describe)
    services.register("runtime.turn.subscribe", observations.subscription)
    services.register("runtime.session.metrics", lambda host, ctx: observations.session)
