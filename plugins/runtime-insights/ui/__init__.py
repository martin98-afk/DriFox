"""消息统计消费卡片快照，工具结果到达或展开详情时按会话和轮次异步查询运行时。"""

from collections import deque
from concurrent.futures import Future
from dataclasses import dataclass
from threading import Thread
from time import monotonic
from weakref import WeakKeyDictionary, WeakSet, finalize, ref

from PyQt5 import sip
from PyQt5.QtCore import QObject, pyqtSignal, pyqtSlot

from .visuals import Details, format_percentage, money, paint_metrics, paint_model, turn_cost


def model_info(ctx):
    full = ctx.get("model_name")
    if not full:
        return None
    namespace, _, model = full.partition("/")
    short = namespace and "/" not in model and model.casefold().startswith(namespace.casefold() + "-")
    name = model if short else full
    if len(name) > 15:
        name = name[:8].rstrip("-./") + "…" + name[-5:].lstrip("-./")
    return {"text": name, "tooltip": f"{full}\n点击切换到目标模型配置"}


def _compact(value, *, tokens=False):
    """只缩写常驻栏，Tooltip 保留完整数值。"""
    if not value or value == "—":
        return value
    prefix = "≈" if value.startswith("≈") else ""
    number = float(value.removeprefix("≈").replace(",", ""))
    if tokens and number < 10_000:
        return value.replace(",", "")
    if number >= 1000:
        scale, unit = (1_000_000, "M") if number >= 999_950 else (1000, "k")
        return prefix + f"{number / scale:.1f}".removesuffix(".0") + unit
    return value if number < 100 else prefix + f"{number:.0f}"


def _activity(ctx, metrics):
    """页脚只显示状态、数量或请求序号和秒数，任务描述留在工具行。"""
    seconds = int(ctx.get("running_tool_s", 0))
    if seconds >= 2:
        count = ctx["running_tools"]
        label = f"工具×{count}" if count > 1 else "工具"
        return f"{label} {seconds}s"
    if (idle := int(ctx.get("output_idle_s", 0))) >= 5:
        # 秒数是距上次可见进度的时间，不能当成网络耗时。工具结果先到时不沿用旧请求。
        number = metrics.get("active_request")
        if number and metrics.get("results_at_send", 0) >= ctx.get("completed_tools", 0):
            return f"请求#{number} {idle}s"
        return f"等待 {idle}s"
    return ""


def elapsed_info(ctx):
    elapsed = ctx.get("elapsed")
    if elapsed is None or (ctx.get("streaming") and ctx.get("waiting")):
        return None
    total = max(0, int(elapsed))
    if total < 60:
        text = f"{total}s"
    elif total < 3600:
        text = f"{total // 60}m {total % 60}s"
    elif total < 86400:
        text = f"{total // 3600}h {total % 3600 // 60}m"
    else:
        text = f"{total // 86400}d {total % 86400 // 3600}h"
    return {"text": text, "tooltip": f"回复耗时 {elapsed:.2f} 秒"}


def _unsubscribe(pending):
    # 退订可能跨进程，卡片销毁和插件卸载不应阻塞 UI。
    def stop():
        try:
            disconnect = pending.result()
            disconnect()
        except Exception:
            pass  # 服务端终态或插件卸载也会释放订阅

    Thread(target=stop, daemon=True, name="runtime-unsubscribe").start()


@dataclass(slots=True, weakref_slot=True, eq=False)
class _Sample:
    card: ref
    length: int = 0
    byte_count: int = 0
    seconds: float = 0
    output: int = 0
    context: int | None = None
    snapshot_bytes: int = 0
    tools: int = 0
    tool_bytes: int = 0
    tool_seconds: float | None = 0.0
    reading: bool = False
    watching: bool = False
    attempted: bool = False
    key: tuple = ()
    record: dict | None = None
    next_read: float = 0.0
    attempts: int = 0
    timed_tokens: int = 0
    timed_ms: float = 0.0
    cancel: finalize | None = None

    def accept(self, record):
        if not record or record == self.record:
            return False
        if self.record and record.get("revision", 0) <= self.record.get("revision", -1):
            return False
        self.record = record
        return True

    def close(self):
        self.watching = self.reading = False
        if self.cancel is not None:
            self.cancel()
            self.cancel = None
            card = self.card()
            if isinstance(card, QObject) and not sip.isdeleted(card):
                card.destroyed.disconnect(self.close)


class Insights(QObject):
    preferences_changed = pyqtSignal()
    tool_ready = pyqtSignal(object, object, object)
    changed = pyqtSignal(object, object, object, bool)

    def __init__(self, pool):
        super().__init__()
        self.tool_ready.connect(self._receive_tool_context)
        self.changed.connect(self._changed)
        self.pool = pool
        self.options = {}
        self.style = "curve"
        self.tips = WeakSet()
        self.samples = WeakKeyDictionary()
        self.rates = WeakKeyDictionary()

    def configure(self):
        read = self.pool.get("plugin.config.read")
        values = read() if read else {}
        self.options = values if isinstance(values, dict) else {}
        style = self.options.get("style")
        self.style = style if style in ("dial", "ring") else "curve"
        self.preferences_changed.emit()

    def enabled(self, name):
        return self.options.get("show_" + name, name in ("model", "elapsed", "speed", "cost")) is True

    def has_metrics(self):
        return any(self.enabled(name) for name in ("speed", "cost", "tokens", "context", "ttft"))

    def _watch(self, sample, ctx):
        if sample.attempted or "runtime.turn.subscribe" not in self.pool:
            return
        sid, tid = sample.key
        if not sid or not tid:
            return
        sample.attempted = sample.watching = True
        refresh = ctx.get("refresh_stats")
        # 卡片可能在 subscribe 返回前已被替换。无论谁先完成，只退订一次。
        pending = Future()
        cancel = sample.cancel = finalize(ctx["card"], pending.add_done_callback, _unsubscribe)
        cancel.atexit = False
        if isinstance(ctx["card"], QObject):
            ctx["card"].destroyed.connect(sample.close)

        def deliver(row, initial=False):
            if sample.watching:
                self.changed.emit(sample, row, refresh, initial)

        def watch():
            try:
                # 先订阅后读取，避免两次调用中间错过工具完成。
                pending.set_result(self.pool["runtime.turn.subscribe"](sid, tid, deliver))
                if not cancel.alive:
                    return
                row = self._read_turn(sid, tid)
                if row:
                    deliver(row, initial=True)
            except Exception:
                cancel()
                deliver(None)

        Thread(target=watch, daemon=True, name="runtime-subscribe").start()

    @pyqtSlot(object, object, object, bool)
    def _changed(self, sample, row, refresh, initial):
        target = sample.card()
        if target is None or not sample.watching or self.samples.get(target) is not sample:
            return
        if not row:
            sample.watching = False
            return
        if not sample.accept(row):
            return
        if row.get("status") != "running" and sample.cancel:
            # 先验证版本，迟到的旧终态不能退订新流。推送的终态由服务端释放。
            if initial:
                sample.cancel()
            else:
                sample.cancel.detach()
        tip = self._visible_tip(target)
        if tip and tip.streaming:
            tip.revision += 1
            tip.show_record((tip.revision, row))
        elif refresh:
            refresh()

    def _read_turn(self, sid, tid):
        try:
            return self.pool["runtime.turn.metrics"](sid, tid)
        except Exception:
            return None

    @pyqtSlot(object, object, object)
    def _receive_tool_context(self, sample, record, refresh):
        card = sample.card()
        if not sample.reading or card is None or (isinstance(card, QObject) and sip.isdeleted(card)):
            return
        sample.reading = False
        if sample.accept(record) and refresh:
            refresh()

    def _tool_context(self, ctx, sample):
        """普通流不轮询。工具完成后等下一次模型投影，复用已展开详情的读数。"""
        tools = ctx.get("completed_tools", 0)
        sid, tid = ctx.get("session_id"), ctx.get("turn_id")
        if not tools:
            return (sample.record or {}).get("context", {}).get("last_request_tokens")
        if not sid or not tid:
            return None
        if sample.tools != tools:
            sample.tools = tools
            sample.tool_bytes = sample.byte_count
            # 计时器跨请求累计。下一段正文的首片只标定起点，排除工具间隙。
            sample.tool_seconds = None if sample.byte_count else 0.0
            sample.seconds = sample.output = 0
            sample.next_read = 0.0
            sample.attempts = 0
        tip = self._visible_tip(ctx["card"])
        if tip and not sample.watching:
            sample.accept(tip.record)
        record = sample.record or {}
        context = record.get("context", {})
        covered = context.get("results_at_send", record.get("evidence", {}).get("results", 0))
        if covered >= tools:
            return context.get("last_request_tokens")
        if not sample.watching and not tip and not sample.reading and sample.attempts < 3 and monotonic() >= sample.next_read:
            sample.attempts += 1
            sample.reading = True
            sample.next_read = monotonic() + 0.8
            refresh = ctx.get("refresh_stats")

            def read():
                self.tool_ready.emit(sample, self._read_turn(sid, tid), refresh)

            Thread(target=read, daemon=True, name="runtime-tool-context").start()
        # 等待下一次投影时保持上次的读数，不能退回会话首屏的估算值。
        return context.get("last_request_tokens")

    def _visible_tip(self, card):
        if self.tips:
            for tip in self.tips:
                if tip.card_id == id(card) and not sip.isdeleted(tip) and tip.isVisible():
                    return tip
        return None

    def _rates(self, card):
        if (rates := self.rates.get(card)) is None:
            rates = self.rates[card] = deque(maxlen=80)
        return rates

    def _timed_rate(self, card, sample, metrics):
        """各次已完成请求独立计时，不能被卡片里残留的正文屏蔽。"""
        tokens = metrics.get("timed_tokens", 0)
        elapsed_ms = metrics.get("generation_ms", 0)
        if not tokens or elapsed_ms < 100:
            return None
        if tokens > sample.timed_tokens and elapsed_ms > sample.timed_ms:
            rate = (tokens - sample.timed_tokens) * 1000 / (elapsed_ms - sample.timed_ms)
            rates = self._rates(card)
            # 迟到的实测时间替换超出本次请求区间的本地采样点。
            while rates and rates[-1][0] >= elapsed_ms / 1000:
                rates.pop()
            rates.append((elapsed_ms / 1000, rate))
            sample.timed_tokens, sample.timed_ms = tokens, elapsed_ms
        return tokens * 1000 / elapsed_ms

    def sample(self, ctx, *, include_series=True):
        usage = ctx.get("token_usage") or {}
        seconds = (usage.get("generation_ms") or 0) / 1000
        output = usage.get("output")
        estimate = not output
        context = usage.get("input") or usage.get("estimated_input")
        live = ctx.get("streaming")
        sample = None
        metrics = {}
        timed_rate = None
        card = ctx["card"]
        if not live and self.samples and (previous := self.samples.pop(card, None)):
            previous.close()
        if live:
            text = ctx.get("live_text") or ""
            delta = ctx.get("live_text_delta")
            sample = self.samples.get(card)
            key = ctx.get("session_id"), ctx.get("turn_id")
            if sample is None or sample.key != key or len(text) < sample.length:
                if sample is not None:
                    sample.close()
                self.rates.pop(card, None)
                sample = self.samples[card] = _Sample(card=ref(card), key=key)
            self._watch(sample, ctx)
            # 会话快照可能已包含前一段正文。换基准后只估算新到达的部分。
            projected = self._tool_context(ctx, sample)
            current = usage.get("total") or context
            if projected:
                sample.context = projected
                sample.snapshot_bytes = sample.tool_bytes
            elif current and current != sample.context:
                sample.context = current
                sample.snapshot_bytes = sample.byte_count
            if delta is not None and sample.length + len(delta) == len(text):
                sample.byte_count += len(delta.encode("utf-8", "replace"))
            elif sample.length != len(text):
                sample.byte_count = len(text.encode("utf-8", "replace"))
            sample.length = len(text)
            estimate = True
            if sample.context:
                new_bytes = max(0, sample.byte_count - sample.snapshot_bytes)
                context = sample.context + (new_bytes + 3) // 4
            # 只估算尚未返回用量的正文，已计量时使用运行时的累计计数和计时。
            output = (max(0, sample.byte_count - sample.tool_bytes) + 3) // 4
            seconds = ctx.get("live_gen_s") or 0
            metrics = (sample.record or {}).get("context", {})
            if metrics.get("request_output_tokens"):
                timed_rate = self._timed_rate(card, sample, metrics)
                output = metrics["output_tokens"]
                estimate = bool(metrics.get("output_is_estimate"))
                seconds = 0
            elif sample.tools:
                timed_rate = self._timed_rate(card, sample, metrics)
                if sample.tool_seconds is None and output:
                    sample.tool_seconds = seconds
                seconds = max(0, seconds - (sample.tool_seconds or 0)) if output else 0
            if seconds - sample.seconds >= 0.1 and output > sample.output:
                rates = self._rates(card)
                rates.append((sample.timed_ms / 1000 + seconds, (output - sample.output) / (seconds - sample.seconds)))
                sample.seconds, sample.output = seconds, output
            elif not seconds:
                sample.output = output
        elif estimate:
            output = usage.get("estimated_output") or ((usage.get("output_bytes") or 0) + 3) // 4
        duration = seconds or (0 if live else ctx.get("elapsed"))
        speed = output / duration if output and duration and duration >= 0.1 else None
        output_label = ("≈" if estimate else "") + f"{output:,}" if output else "—"
        ttft = usage.get("ttft_ms") or metrics.get("ttft_ms")
        if metrics.get("request_output_tokens"):
            speed = timed_rate
        elif sample and sample.tools:
            approximate = bool(metrics.get("output_is_estimate"))
            if not speed and timed_rate:
                speed, estimate = timed_rate, approximate
            prior = metrics.get("prior_output_tokens")
            if prior and metrics.get("results_at_send") == sample.tools:
                output_label = ("≈" if output or approximate else "") + f"{prior + output:,}"
            elif reported := metrics.get("output_tokens"):
                output_label = ("≈" if approximate else "") + f"{reported:,}"
            elif sample.byte_count:
                output_label = f"≈{(sample.byte_count + 3) // 4:,}"
        activity = _activity(ctx, metrics) if live and not ctx.get("waiting") else ""
        if activity:
            speed = None
        return dict(
            activity=activity,
            speed=("≈" if estimate else "") + f"{speed:.1f}" if speed else "—",
            output=output_label,
            cost=turn_cost(metrics) if live else usage.get("turn_cost"),
            ttft_ms=ttft,
            context=metrics.get("measured_input_tokens") or context,
            series=tuple(self.rates.get(card, ())) if include_series else (),
            limit=(usage.get("live_limit") if live else None) or usage.get("limit"),
            tool_phase=bool(live and ctx.get("completed_tools") and not output),
            projected=not (metrics.get("measured_input_tokens") or (not live and usage.get("input"))),
            average=not live and not seconds,
            estimate=estimate,
        )

    def footer(self, ctx):
        if ctx.get("role") != "assistant":
            return None
        if not self.has_metrics():
            return None
        tip = self._visible_tip(ctx["card"])
        stats = self.sample(ctx, include_series=tip is not None)
        if tip:
            tip.refresh(ctx, stats)
            if tip.streaming and not ctx["streaming"]:
                # 落定优先，迟到的流式读数由 revision 丢弃。
                tip.streaming = False
                self._load(tip, ctx)
            elif (tip.streaming and not tip.loading and monotonic() >= tip.next_read
                  and not self.samples[ctx["card"]].watching):
                self._load(tip, ctx)
        parts = []
        # 工具和思考阶段没有正文采样，保留入口，不显示虚假的零速率。
        live = ctx.get("streaming") and not ctx.get("waiting")
        speed = stats["speed"] if self.enabled("speed") and (live or stats["speed"] != "—") else ""
        activity = stats["activity"]
        if activity:
            speed = ""
        elif speed:
            speed = _compact(speed)
            parts.append(speed + " t/s")
        extras = [activity] if activity else []
        if self.enabled("cost"):
            if stats["cost"]:
                extras.append(money(stats["cost"], compact=True))
            elif not activity and (stats["output"] != "—" or (live and not speed)):
                extras.append("$—")
        if self.enabled("tokens") and stats["output"] != "—":
            extras.append(_compact(stats["output"], tokens=True) + " tok")
        if self.enabled("context") and stats["limit"] and stats["context"]:
            extras.append(format_percentage(stats["context"] / stats["limit"], live, stats))
        if self.enabled("ttft") and stats["ttft_ms"]:
            extras.append(f"首字 {stats['ttft_ms'] / 1000:.2f}s")
        parts.extend(extras)
        if not parts:
            if not ctx.get("turn_id") or ctx.get("elapsed") is None:
                return None
            parts.append("轮次统计")
        return {"text": "  ".join(parts), "decoration": (self.style, speed, "  ".join(extras))}

    def tooltip(self, ctx):
        tip = Details(ctx, self.sample(ctx), self.style)
        self.tips.add(tip)
        sid, tid = ctx.get("session_id"), ctx.get("turn_id")
        if sid and tid and "runtime.session.metrics" in self.pool:
            # 只在展开时汇总其他轮次，当前轮随订阅刷新，避免重复计入。
            def load_session():
                try:
                    other = self.pool["runtime.session.metrics"](sid, exclude_turn_id=tid)
                    tip.session_loaded.emit(other)
                except Exception:
                    pass  # 数据不可用或悬浮卡已关闭

            Thread(target=load_session, daemon=True, name="runtime-session-cost").start()
        sample = self.samples.get(ctx["card"])
        if tip.streaming and sample and sample.watching and sample.record:
            tip.show_record((tip.revision, sample.record))
        else:
            self._load(tip, ctx)
        return tip

    def _load(self, tip, ctx):
        # 复用已有的流式节拍，只在提示可见时读取运行时，无常驻轮询。
        tip.next_read = monotonic() + 0.8
        tip.loading = True
        tip.revision += 1
        revision = tip.revision
        sid, tid = ctx.get("session_id"), ctx.get("turn_id")
        if not sid or not tid:
            tip.show_record((revision, None))
            return

        def load():
            data = self._read_turn(sid, tid)
            try:
                tip.loaded.emit((revision, data))
            except RuntimeError:
                pass  # 已切换会话或关闭卡片

        Thread(target=load, daemon=True, name="runtime-insights").start()

    def close(self):
        self.blockSignals(True)
        for sample in list(self.samples.values()):
            sample.close()
        self.samples.clear()
        self.rates.clear()
        for tip in list(self.tips):
            try:
                tip.close()
            except RuntimeError:
                pass
        self.tips.clear()


def register_ui(registry):
    from drifox_zero.sdk import pool_for

    insights = Insights(pool_for(surface="ui"))
    slots = registry["ui.slots"]
    insights.configure()
    slots(
        "register", slot="footer:stat", entry_id="runtime-model",
        provider=lambda ctx: model_info(ctx) if insights.enabled("model") else None,
        priority=17, metadata={"paint": paint_model, "extra_width": 11, "immediate": True, "elide": True,
                               "on_click": lambda ctx: ctx["select_model"]()},
    )
    slots(
        "register", slot="footer:stat", entry_id="runtime-elapsed",
        provider=lambda ctx: elapsed_info(ctx) if insights.enabled("elapsed") else None,
        priority=16, metadata={"immediate": True},
    )

    def mount_metrics():
        slots(
            "register", slot="footer:stat", entry_id="runtime-insights", provider=insights.footer,
            metadata=dict(immediate=True, paint=paint_metrics, tooltip_factory=insights.tooltip,
                          extra_width=8 if insights.style == "curve" or not insights.enabled("speed") else 22),
            priority=15,
        )

    def changed(payload):
        if payload.get("plugin_name") != "runtime-insights":
            return
        insights.configure()
        if not insights.has_metrics():
            for sample in list(insights.samples.values()):
                sample.close()
            insights.samples.clear()
        # 重挂统计项触发所有已显示卡片刷新，并关闭旧样式的预览。保留现有计时与采样。
        slots("unregister", slot="footer:stat", entry_id="runtime-insights")
        mount_metrics()

    mount_metrics()
    if events := insights.pool.get("ui.events"):
        events()["subscribe"]("plugin.config.changed", changed)
    if "plugin.config.write" in insights.pool:
        from .settings import register_settings

        register_settings(slots, insights)
    insights.pool.on_dispose(insights.close)
