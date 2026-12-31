"""按消息轮次记录公共端口的计数。只存数值和运行时标识，不持有消息、授权或驱动。"""

from collections import OrderedDict
from collections.abc import Callable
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


def _cost(usage):
    value = usage.get("cost_usd")
    if type(value) in (float, int) and 0 <= value < 2**53:
        return value, usage.get("cost_reported") is not True
    return None


def _add_cost(ctx, cost):
    if cost is None:
        ctx["unpriced_requests"] += 1
        return
    amount, estimated = cost
    ctx["priced_requests"] += 1
    ctx["cost_usd"] += amount
    ctx["cost_is_estimate"] |= estimated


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
            cost_usd=0.0,
            cost_is_estimate=False,
            priced_requests=0,
            unpriced_requests=0,
            measured_input_tokens=0,
            request_output_tokens=0,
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


def _copy_row(row):
    # 只有这三组是可变容器，其余字段和组内值均为标量。
    return dict(
        row, context=row["context"].copy(), evidence=row["evidence"].copy(), permissions=row["permissions"].copy()
    )


class Turn:
    def __init__(self, store, key, driver, temporary):
        self.store, self.key, self.temporary = store, key, temporary
        self.started = monotonic()
        self._next_usage = 0.0
        self._live_cost = None
        self._live_ms: float | None = None
        self._request_active = False
        self.row = _empty(driver)
        self.pending = {}
        self.supplement: Callable[[], dict | None] | None = None
        self.lock = RLock()

    def _include_live_usage(self, ctx):
        # 仅合并还未结算的本次请求。流中作用于副本，取消时保留最后一次实测值。
        if self._live_cost is not None or self._live_ms is not None:
            _add_cost(ctx, self._live_cost)
        if self._live_ms is None:
            return
        ctx["output_tokens"] = ctx["prior_output_tokens"] + ctx["request_output_tokens"]
        if self._live_ms:
            ctx["timed_tokens"] += ctx["request_output_tokens"]
            ctx["generation_ms"] += self._live_ms

    def snapshot(self):
        with self.lock:
            data = _copy_row(self.row)
            if data["status"] == "running":
                data["elapsed_ms"] = round((monotonic() - self.started) * 1000)
                self._include_live_usage(data["context"])
                # 只有模型请求尚未交回 assistant 事件时才显示。工具执行和终态不沿用旧序号。
                if self._request_active:
                    data["context"]["active_request"] = data["context"]["sends"]
            return data

    def request(self, estimated_input=0, limit=0, *, retry=False):
        with self.lock:
            ctx = self.row["context"]
            self.row["revision"] += 1
            self.pending = {}
            self._request_active = True
            self._live_cost = None
            self._next_usage = 0.0
            self._live_ms = None
            ctx.update(
                request_output_tokens=0,
                sends=ctx["sends"] if retry else ctx["sends"] + 1,
                results_at_send=self.row["evidence"]["results"],
                prior_output_tokens=ctx["output_tokens"],
                last_request_tokens=_positive(estimated_input),
                input_is_estimate=True,
                limit=_positive(limit),
            )
        self.store.publish(self)

    def stream_usage(self, usage, elapsed_ms, ttft_ms):
        """透传当前请求的累计用量，密集上报时限制跨进程通知频率。"""
        prompt = _positive(usage.get("prompt_tokens"))
        output = _positive(usage.get("completion_tokens"))
        with self.lock:
            if self.row["status"] != "running":
                return
            ctx = self.row["context"]
            new_prompt = prompt and (ctx["input_is_estimate"] or ctx["last_request_tokens"] != prompt)
            new_output = output and ctx["request_output_tokens"] != output
            cost = _cost(usage)
            if not (new_prompt or new_output or cost != self._live_cost):
                return
            self._live_cost = cost
            if new_prompt:
                ctx.update(last_request_tokens=prompt, measured_input_tokens=prompt, input_is_estimate=False)
            first = new_output and not ctx["request_output_tokens"]
            if new_output:
                ctx["request_output_tokens"] = output
                self._live_ms = elapsed_ms - ttft_ms if 0 < ttft_ms < elapsed_ms else 0
                ctx["ttft_ms"] = ctx["ttft_ms"] or _positive(ttft_ms)
            self.row["revision"] += 1
            now = monotonic()
            if not first and not new_prompt and now < self._next_usage:
                return
            self._next_usage = now + 0.2
        self.store.publish(self)

    def reply(self, result):
        # 部分驱动重建 assistant 事件，只在两次回调之间保存模型端的数字。
        with self.lock:
            self.pending = {k: _positive(result.get(k)) for k in ("elapsed_ms", "ttft_ms", "limit")}
            usage = result.get("usage") or {}
            self.pending["cost"] = _cost(usage)
            for key in ("prompt_tokens", "completion_tokens"):
                self.pending[key] = _positive(usage.get(key))
            if not self.pending["completion_tokens"]:
                self.pending["estimated_output"] = result["estimated_output"] = _estimate(result)

    def assistant(self, event):
        with self.lock:
            ctx = self.row["context"]
            self.row["revision"] += 1
            self._request_active = False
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
            _add_cost(ctx, reply.get("cost") or _cost(usage) or self._live_cost)
            self._live_cost = None
            if ctx["priced_requests"]:
                event["turn_cost"] = dict(
                    usd=ctx["cost_usd"], estimated=ctx["cost_is_estimate"], partial=bool(ctx["unpriced_requests"])
                )
            ctx["request_output_tokens"] = output or 0
            self._live_ms = None
            if prompt:
                ctx["measured_input_tokens"] = prompt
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
            self._include_live_usage(self.row["context"])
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
        self.publish(turn, finished=row)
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
                return _copy_row(row)
        if row := self._read_archive(*key).get(key[1]):
            return row
        return _provider_metrics(session_id, turn_id)

    def describe(self, session_id, turn_id):
        if row := self.metrics(session_id, turn_id):
            return {k: row[k] for k in ("runtime_id", "runtime_label", "status")}

    def session(self, session_id, *, exclude_turn_id=None):
        sid = _key(session_id)
        rows = self._read_archive(sid)
        with self.lock:
            rows.update({k: r for (s, k), r in self.recent.items() if s == sid})
            rows.update({k: t.snapshot() for (s, k), t in self.active.items() if s == sid})
        if exclude_turn_id:
            rows.pop(_key(exclude_turn_id), None)
        result: dict[str, Any] = dict(
            turns=len(rows),
            cost_usd=0.0,
            cost_is_estimate=False,
            priced_requests=0,
            unpriced_requests=0,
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
            ctx = row["context"]
            result["cost_usd"] += ctx.get("cost_usd", 0.0)
            result["cost_is_estimate"] |= ctx.get("cost_is_estimate", False)
            result["priced_requests"] += ctx.get("priced_requests", 0)
            result["unpriced_requests"] += ctx.get("unpriced_requests", ctx["sends"])
            result["output_tokens"] += ctx["output_tokens"]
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
                    if group := self.listeners.get(key):
                        group.pop(token, None)
                        if not group:
                            del self.listeners[key]

            scope = ctx.scope
            if isinstance(callback, RemoteCall):
                if callback.check:
                    callback.check()
                callback.notify = True
                scope = getattr(callback.check, "scope", None) or scope
            with self.lock:
                group = self.listeners.setdefault(key, {})
                group[token] = (callback, disconnect)
                try:
                    stop = scope.on_dispose(disconnect) if scope else disconnect
                    if token in group:
                        group[token] = (callback, stop)
                    return stop
                except BaseException:
                    disconnect()
                    raise

        return subscribe

    def publish(self, turn, *, finished=None):
        with self.lock:
            group = self.listeners.get(turn.key)
            if not group:
                return
            # 同一消息重新生成后，旧驱动的迟到通知不能覆盖新轮次或断开它的订阅。
            if finished is None:
                if self.active.get(turn.key) is not turn:
                    return
            elif self.recent.get(turn.key) is not finished:
                return
            targets = tuple(group.items())
            # 先固定版本，避免第一个监听者的重入操作改写后面监听者看到的事件。
            row = turn.snapshot() if finished is None else finished
        shared = finished is not None or len(targets) > 1
        for token, (callback, stop) in targets:
            # 前面的回调可能在投递中主动退订或卸载整个插件。
            if token not in group:
                continue
            try:
                callback(_copy_row(row) if shared else row)
            except Exception:
                stop()
            else:
                if finished is not None:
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
