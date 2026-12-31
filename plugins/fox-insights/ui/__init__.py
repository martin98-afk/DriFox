"""消息统计只消费卡片快照。展开后才按会话和轮次异步查询 Fox。"""

from collections import deque
from dataclasses import dataclass
from threading import Thread
from time import monotonic
from weakref import WeakKeyDictionary, WeakSet

from PyQt5 import sip

from .visuals import Details, format_percentage, paint_elapsed, paint_metrics, paint_model


def _compact(value):
    return f"{value / 1000:.1f}k" if value >= 1000 else str(value)


def model_info(ctx):
    full = ctx.get("model_name")
    if not full:
        return None
    namespace, _, model = full.partition("/")
    short = namespace and "/" not in model and model.casefold().startswith(namespace.casefold() + "-")
    return {"text": model if short else full, "tooltip": f"{full}\n点击切换到目标模型配置"}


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


@dataclass(slots=True)
class _Sample:
    length: int = 0
    byte_count: int = 0
    seconds: float = 0
    output: int = 0
    context: int | None = None
    snapshot_bytes: int = 0


class Insights:
    def __init__(self, pool):
        self.pool = pool
        self.tips = WeakSet()
        self.samples = WeakKeyDictionary()
        self.rates = WeakKeyDictionary()

    def sample(self, ctx):
        usage = ctx.get("token_usage") or {}
        seconds = (usage.get("generation_ms") or 0) / 1000
        output = usage.get("output")
        estimate = not output
        context = usage.get("input") or usage.get("estimated_input")
        live = ctx.get("streaming")
        if live:
            text = ctx.get("live_text") or ""
            delta = ctx.get("live_text_delta")
            card = ctx["card"]
            sample = self.samples.get(card)
            if sample is None or len(text) < sample.length:
                self.rates.pop(card, None)
                sample = self.samples[card] = _Sample()
            # 会话快照可能已包含前一段正文。换基准后只估算新到达的部分。
            current = usage.get("total") or context
            if current and current != sample.context:
                sample.context = current
                sample.snapshot_bytes = sample.byte_count
            if delta is not None and sample.length + len(delta) == len(text):
                sample.byte_count += len(delta.encode("utf-8", "replace"))
            elif sample.length != len(text):
                sample.byte_count = len(text.encode("utf-8", "replace"))
            sample.length = len(text)
            output, estimate = (sample.byte_count + 3) // 4, True
            if sample.context:
                new_bytes = max(0, sample.byte_count - sample.snapshot_bytes)
                context = sample.context + (new_bytes + 3) // 4
            seconds = ctx.get("live_gen_s") or 0
            # 采样窗口使用出字秒数。首个片段没有时间跨度，不计入瞬时速率。
            if seconds - sample.seconds >= 0.1 and output > sample.output:
                rates = self.rates.setdefault(card, deque(maxlen=80))
                rates.append((seconds, (output - sample.output) / (seconds - sample.seconds)))
                sample.seconds, sample.output = seconds, output
            elif not seconds:
                sample.output = output
        elif estimate:
            output = ((usage.get("output_bytes") or 0) + 3) // 4
        duration = seconds or (0 if live else ctx.get("elapsed"))
        speed = output / duration if output and duration and duration >= 0.1 else None
        return dict(
            speed=("≈" if estimate else "") + f"{speed:.1f}" if speed else "—",
            output=("≈" if estimate else "") + f"{output:,}" if output else "—",
            context=context,
            series=tuple(self.rates.get(ctx["card"], ())),
            limit=(usage.get("live_limit") if live else None) or usage.get("limit"),
            projected=bool(live) or not usage.get("input"),
            average=not live and not seconds,
            estimate=estimate,
        )

    def footer(self, ctx):
        if ctx.get("role") != "assistant":
            return None
        stats = self.sample(ctx)
        for tip in tuple(self.tips):
            if tip.card_id == id(ctx["card"]) and not sip.isdeleted(tip) and tip.isVisible():
                tip.refresh(ctx, stats)
                if tip.streaming and not ctx["streaming"]:
                    # 落定优先，迟到的流式读数由 revision 丢弃。
                    tip.streaming = False
                    self._load(tip, ctx)
                elif tip.streaming and not tip.loading and monotonic() >= tip.next_read:
                    self._load(tip, ctx)
        parts = []
        # 工具和思考阶段没有正文采样，保留入口，不显示虚假的零速率。
        live = ctx.get("streaming") and not ctx.get("waiting")
        speed = stats["speed"] if live or stats["speed"] != "—" else ""
        if speed:
            parts.append(speed + " t/s")
        context = ""
        ratio = None
        if value := stats["context"]:
            if limit := stats["limit"]:
                ratio = value / limit
                context = format_percentage(ratio, live, stats)
            else:
                prefix = "≈" if stats["projected"] else ""
                context = "上下文 " + prefix + _compact(value)
            parts.append(context)
        if not parts:
            if not ctx.get("turn_id") or ctx.get("elapsed") is None:
                return None
            parts.append("轮次统计")
        return {"text": "  ·  ".join(parts), "decoration": (speed, context, ratio)}

    def tooltip(self, ctx):
        tip = Details(ctx, self.sample(ctx))
        self.tips.add(tip)
        self._load(tip, ctx)
        return tip

    def _load(self, tip, ctx):
        # 复用已有的流式节拍，只在提示可见时读取 Fox，无常驻轮询。
        tip.next_read = monotonic() + 0.8
        tip.loading = True
        tip.revision += 1
        revision = tip.revision
        sid, tid = ctx.get("session_id"), ctx.get("turn_id")
        if not sid or not tid:
            tip.render((revision, None))
            return

        def load():
            try:
                data = self.pool["service.fox-runtime:turn"](sid, tid)
            except Exception:
                data = None
            try:
                tip.loaded.emit((revision, data))
            except RuntimeError:
                pass  # 已切换会话或关闭卡片

        Thread(target=load, daemon=True, name="fox-insights").start()

    def close(self):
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
    slots(
        "register", slot="footer:stat", entry_id="fox-model", provider=model_info,
        priority=17, metadata={"paint": paint_model, "extra_width": 16, "immediate": True, "elide": True, "on_click": lambda ctx: ctx["select_model"]()},
    )
    slots("register", slot="footer:stat", entry_id="fox-elapsed", provider=elapsed_info, priority=16, metadata={"immediate": True, "paint": paint_elapsed, "extra_width": 20})
    slots(
        "register", slot="footer:stat", entry_id="fox-insights", provider=insights.footer,
        metadata={"immediate": True, "paint": paint_metrics, "extra_width": 54, "tooltip_factory": insights.tooltip}, priority=15,
    )
    insights.pool.on_dispose(insights.close)
