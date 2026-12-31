# -*- coding: utf-8 -*-
"""OpenAI chat/completions 流式事件接收器 — 系统插件实现（id="openai_chat"）。

职责边界（两层契约的第二层）：
- 接收 transport 归一后的 StreamEvent 流
- 驱动 worker 状态机（_process_response 原地搬迁，行为逐点等价）
- 不负责：协议形状识别（属 ProtocolTransport）、请求组装、重试/取消

历史修复一栏（搬迁不重写，全部保留）：
- Qwen/DashScope 并行 tool_call：index→id 映射、孤立 buffer 跳过避免死锁
- Gemini thought_signature：随 tool_call_done 透传
- 截断/过滤/空响应检测（length/content_filter/异常空流 → StreamInterruptedError）
- 超长 arguments JSON 解析：>1000 字符跳过逐块解析，避免 O(n²) 异常开销
- 流结束时保留完整 arguments，由 worker 一次校验并反馈
- 流式 RSS 增量 > 200MB 自适应 GC + 流结束 final gc.collect
- batch 阈值：reasoning 20 字/80ms、content 120 字/80ms（性能优化）
- 工具调用出现时强制冲刷内容批处理（避免内容排队到工具执行后才出现）
- 优先 raw_id 匹配 buffer 失败后回落 index map（避免孤立 chunk 错合并）
- 新增 buffer 必须含 name（孤立 delta chunk 跳过）
"""

from __future__ import annotations

import gc
import json
import os
import time
from contextlib import nullcontext
from io import StringIO
from typing import Any, Callable, Dict, Iterable, Optional, Set, Tuple

# 可选依赖：psutil 用于内存诊断（不强制）
try:
    import psutil as _psutil

    _HAS_PSUTIL = True
except ImportError:
    _psutil = None
    _HAS_PSUTIL = False

from loguru import logger

from drifox_zero.sdk import SinkContext, StreamEvent, StreamInterruptedError
from drifox_zero.sdk import (
    StreamingLineCounter,
    append_text_block,
    build_progress_payload,
    extract_partial_path,
    should_emit_progress,
)


def _record_usage(ctx, usage, update=None):
    get = usage.get if isinstance(usage, dict) else lambda key, default=None: getattr(usage, key, default)
    counters = {key: get(key, 0) for key in ("prompt_tokens", "completion_tokens", "total_tokens")}
    if get("cost_usd") is not None:
        counters["cost_usd"] = get("cost_usd")
    try:
        stats = (update or ctx.cache_tracker.record_usage)(usage)
        if update and stats:
            counters.update(prompt_tokens=stats.prompt_tokens, completion_tokens=stats.completion_tokens)
        if stats and (stats.cache_read_tokens or stats.cache_creation_tokens):
            counters.update(
                cache_read=stats.cache_read_tokens,
                cache_write_5m=stats.cache_creation_5m_tokens,
                cache_write_1h=stats.cache_creation_1h_tokens,
            )
    except Exception:
        logger.debug("缓存用量解析失败，保留模型上报的计数")
    ctx.last_usage = counters


class _ContentBatch:
    """原始片段逐包保留。正文块在对外通知前合并，避免每个小包都复制整段回复。"""

    def __init__(self):
        self.text = ""
        self.recorded = 0

    def record(self, ctx: SinkContext) -> None:
        if self.recorded < len(self.text):
            ctx.response_content_blocks = append_text_block(ctx.response_content_blocks, self.text[self.recorded :])
            self.recorded = len(self.text)

    def flush(self, ctx: SinkContext) -> None:
        self.record(ctx)
        text, self.text, self.recorded = self.text, "", 0
        ctx.emit("content_received", text)


_PREVIEW_ARGUMENT_LIMIT = 1000


class _ToolArguments:
    """短参数直接预览。长参数分调用追加，推送进度、切换事件和退出时交付原文。"""

    def __init__(self):
        self.pending: dict[str, tuple[dict, StringIO]] = {}

    def append_tail(self, call_id: str, function: dict, delta: str) -> int:
        current = self.pending.get(call_id)
        if current is None:
            if not delta:
                return len(function["arguments"])
            # 只积累两帧之间的后缀，避免把上一帧完整参数再复制一份。
            stream = StringIO()
            self.pending[call_id] = function, stream
        else:
            stream = current[1]
        stream.write(delta)
        return len(function["arguments"]) + stream.tell()

    def flush(self) -> None:
        for function, stream in self.pending.values():
            function["arguments"] += stream.getvalue()
        self.pending.clear()


class OpenAIChatStreamSink:
    """OpenAI chat/completions 流式事件接收器（默认实现）。

    consume(events, ctx) → (tool_calls_found, tool_args_pending)
    events 为 transport.to_events 产出的 StreamEvent 迭代器。
    ctx 为 worker 适配层，暴露：
      - 状态：current_tool_calls / tool_calls_buffer / tool_calls_index_to_id /
        response_content_blocks / response_chunks / chunks_total_len /
        reasoning_content / reasoning_chunks / last_usage / cache_tracker /
        waiting_tool_params / previewed_tool_call_ids / last_progress_len /
        last_progress_ts / last_est_len / last_line_est /
        is_cancelled / streaming_rss_base / mem_total_chunks_logged /
        current_response / stream_lock / last_ttft_ms /
        llm_req_t0 / mem_diag_enabled /
        token_update_callback / accumulated_tokens / stream
      - 回调：tool_start_callback
      - 工具集合：DEFERRED_PREVIEW_TOOLS
      - emit(name, *args)：发射原 Qt 信号同名事件
    """

    id = "openai_chat"

    def consume(self, events: Iterable[Any], ctx: "SinkContext") -> Tuple[bool, bool]:
        """消费 StreamEvent 序列，行为等价于原 ModelExchange._process_response。

        返回 (tool_calls_found, tool_args_pending)：给 worker 决定后续工具执行流。
        ctx 满足 plugins.model_backend.contracts.stream_sink.SinkContext 协议。
        """
        batch = _ContentBatch()
        arguments = _ToolArguments()
        # 同一流可能多次上报累计用量。旧版第三方追踪器仍支持逐事件回调。
        stream_usage = getattr(getattr(ctx, "cache_tracker", None), "stream_usage", None)
        try:
            with stream_usage() if ctx.stream and callable(stream_usage) else nullcontext() as update:
                return self._consume(events, ctx, batch, arguments, update)
        finally:
            arguments.flush()
            # 迭代器报错时不额外发信号，但重试、恢复仍能读到最后一批正文。
            batch.record(ctx)

    def _consume(
        self, events: Iterable[Any], ctx: SinkContext, batch: _ContentBatch, arguments: _ToolArguments, update
    ) -> Tuple[bool, bool]:
        # 🛡️ 保存响应引用，供 cancel() 安全中断流式等待。
        # 锁内写入：与 _abort_current_stream 的锁内读取配对，避免 cancel 抢在
        # 赋值前进锁读到 None 而跳过 shutdown（取消即时性降级为等下一个 chunk）。
        with ctx.stream_lock:
            ctx.current_response = ctx.response  # 形参由 worker 适配层注入
        ctx.response_content_blocks = []
        ctx.current_tool_calls = {}  # 改成字典，key 是 tool_call_id
        ctx.tool_calls_buffer = {}
        # Qwen/DashScope 流式 tool_calls：chunk 2+ 会清空 tc.id，用 index→id 映射回真实 id
        ctx.tool_calls_index_to_id = {}
        line_counters: dict[str, StreamingLineCounter] = {}
        reasoning_started_this_call = False  # 本轮 API 调用是否已发射 thinking_started
        content_visible = reasoning_visible = False
        _reasoning_batch = ""  # 批量积累 reasoning，减少信号频率
        _reasoning_batch_time = time.monotonic()  # 上次发射时间
        _content_batch_time = time.monotonic()  # 上次发射 content 的时间
        last_content = last_reasoning = None
        chunk_count = 0  # 事件计数器（原 chunk 计数器），用于定期 mem diag
        ctx.mem_total_chunks_logged = 0  # 累计流式 chunk 计数
        # 🛡️ 流式结束校验：跟踪最后一个 chunk 的 finish_reason，识别服务端截断/过滤
        # 修复前从不检查 finish_reason：max_tokens 截断（length）/内容过滤（content_filter）
        # 被静默当「正常完成」→ 回复到一半无报错停止（工具调用迭代最易触达截断）
        last_finish_reason = None
        completion_usage = None
        saw_any_chunk = False  # 是否收到过任意事件（区分空迭代 vs 仅 usage/finish）
        # 流式开始时记录 RSS 基线（用于自适应 GC）
        ctx.streaming_rss_base = 0.0
        if _HAS_PSUTIL and _psutil is not None:
            try:
                ctx.streaming_rss_base = _psutil.Process(os.getpid()).memory_info().rss / 1024 / 1024
            except Exception:
                pass

        def _flush_content_batch():
            """强制冲刷 content 批次（检测到 tool_call 时清空，避免文本滞留）。"""
            nonlocal _content_batch_time
            if batch.text:
                batch.flush(ctx)
                _content_batch_time = time.monotonic()

        def _flush_reasoning_batch():
            nonlocal _reasoning_batch, _reasoning_batch_time
            if not _reasoning_batch:
                return
            ctx.emit("reasoning_content_received", _reasoning_batch)
            _reasoning_batch = ""
            _reasoning_batch_time = time.monotonic()

        def _check_mem_diag():
            """每 100 事件触发一次 mem diag 日志 + 自适应 GC（不计数）。"""
            # 每处理 5 个 chunk 就让渡一次 CPU，确保主线程能及时处理排队的 Qt 信号
            # 避免 content_received 等信号堆积到工具执行完毕后一次性处理
            # 原注释保留（搬迁字面）
            # 每处理 100 个 chunk 记录一次流式内存快照
            if chunk_count % 100 == 0 and ctx.mem_diag_enabled:
                # [T28 L4] 计数器替代 sum（每 100 chunk 一次，长响应下省 O(chunks)）
                chunks_total = ctx.chunks_total_len
                ctx.mem_total_chunks_logged += 1
                rss_str = ""
                if _HAS_PSUTIL and _psutil is not None:
                    try:
                        rss = _psutil.Process(os.getpid()).memory_info().rss / 1024 / 1024
                        rss_str = f"rss={rss:.1f}MB "
                    except Exception:
                        pass
                logger.debug(
                    f"[MEM] streaming chunk#{chunk_count} "
                    f"{rss_str}"
                    f"_response_chunks#{len(ctx.response_chunks)} "
                    f"~{chunks_total // 1024}KB tool_calls@{len(ctx.current_tool_calls)}"
                )

                # 自适应 GC：每 100 chunk 收集一次，RSS 增量 > 200MB 时堆压缩
                # 🔧 修复：仅在 MEM_DIAG 启用时才执行 gc.collect()，避免无条件 stop-the-world GC 阻塞 UI
                if chunk_count % 100 == 0 and ctx.mem_diag_enabled:
                    freed = gc.collect()
                    if freed > 10:
                        logger.debug(f"[MEM] 流式 gc.collect() 释放了 {freed} 个对象")
                    # 在此作用域内获取 RSS，不依赖外部块
                    _gc_rss = 0.0
                    if _HAS_PSUTIL and _psutil is not None:
                        try:
                            _gc_rss = _psutil.Process(os.getpid()).memory_info().rss / 1024 / 1024
                        except Exception:
                            pass
                    if _gc_rss > 0 and ctx.streaming_rss_base > 0 and (_gc_rss - ctx.streaming_rss_base) > 200:
                        _delta = _gc_rss - ctx.streaming_rss_base
                        try:
                            # ⚠️ 这里原本还有 msvcrt._heapmin() 与 kernel32.HeapCompact(heap, 0)。
                            # 项目内 T10 实测结论：Python 3.14 下 HeapCompact **100% 抛 access
                            # violation**。该 AV 虽会落到下面的 except 被吞掉，但 Windows 进程堆
                            # 已被触碰过，进程之后处于不可信状态——后续任意分配/释放都可能随机
                            # 崩溃，而崩溃点会落在完全无关的代码上（例如 openai/_streaming.py），
                            # 极难归因。更何况这段代码跑在 worker 线程，与主线程/Qt 的并发堆
                            # 操作叠加，风险更高。堆压缩的收益远不抵风险，只保留纯 Python 侧 GC。
                            gc.collect()  # 触发 pymalloc arena 合并
                            logger.info(f"[MEM] 流式 RSS 增量 {_delta:.0f}MB>200MB，已触发自适应 GC")
                        except Exception as e:
                            logger.debug(f"[MEM] 自适应 GC 失败: {e}")
            # processEvents() 从 worker 线程调用仅处理 worker 线程自身事件，
            # 不会处理主线程事件队列中的跨线程 Qt 信号，因此对内容渲染无帮助。
            # 核心修复见上方「检测到 tool_calls 时强制冲刷正文批次」。
            # if chunk_count % 10 == 0:
            #     QCoreApplication.processEvents()

        for ev in events:
            saw_any_chunk = True
            etype = ev.type
            if arguments.pending and etype != "tool_args_delta":
                arguments.flush()
            if etype != "content_delta" and batch.text:
                # 使用量回调等也能读取到最新正文，沿用原信号批次和发射顺序。
                batch.record(ctx)

            # 先提交上一段，再处理工具/正文事件。短摘要不能等到参数流结束才出现。
            if _reasoning_batch and etype != "reasoning_delta":
                _flush_reasoning_batch()
            if ctx.is_cancelled:
                _flush_reasoning_batch()
                _flush_content_batch()
                return (False, False)  # 返回元组而不是单个布尔值

            # ---------- usage 事件（可能与 finish 同 chunk，独立 finish_reason） ----------
            if etype == "usage":
                usage = ev.usage or {}
                if usage:
                    if ctx.stream:
                        _record_usage(ctx, usage, update)
                    else:
                        completion_usage = usage
                chunk_count += 1
                _check_mem_diag()
                continue

            # ---------- finish 事件（流末尾，携带 finish_reason） ----------
            if etype == "finish":
                _fr = ev.finish_reason or None
                if _fr:
                    last_finish_reason = _fr
                chunk_count += 1
                _check_mem_diag()
                continue

            # ---------- content_delta：正文增量 ----------
            if etype == "content_delta":
                content = ev.text or ""
                # 📊 TTFT：首个有实际内容的事件（思考/正文/工具调用）距请求发出的延迟。
                if ctx.last_ttft_ms <= 0.0 and content:
                    try:
                        ctx.last_ttft_ms = round((time.monotonic() - ctx.llm_req_t0) * 1000, 1)
                    except Exception:
                        pass
                if content:
                    # 性能优化：使用 list append + join 代替字符串拼接
                    ctx.response_chunks.append(content)
                    ctx.chunks_total_len += len(content)
                    # 上游可能在两包之间停顿数秒。先交付首段可见内容，后续才按字数与时间合并。
                    batch.text += content
                    now = time.monotonic()
                    first = not content_visible and bool(content.strip())
                    # 稀疏流逐包交付，突发流按字符数或时间合并，始终在消费线程内发信号。
                    sparse = last_content is not None and now - last_content >= 0.012
                    last_content = now
                    if first or sparse or len(batch.text) >= 120 or now - _content_batch_time >= 0.035:
                        content_visible |= first
                        batch.flush(ctx)
                        _content_batch_time = now
                chunk_count += 1
                _check_mem_diag()
                continue

            # ---------- reasoning_delta：思考增量 ----------
            if etype == "reasoning_delta":
                reasoning_delta = ev.text or ""
                # 📊 TTFT：reasoning 也算实际内容
                if ctx.last_ttft_ms <= 0.0 and reasoning_delta:
                    try:
                        ctx.last_ttft_ms = round((time.monotonic() - ctx.llm_req_t0) * 1000, 1)
                    except Exception:
                        pass
                if reasoning_delta:
                    _flush_content_batch()
                    if not reasoning_started_this_call:
                        reasoning_started_this_call = True
                        ctx.emit("thinking_started")  # 原 signal 无参数
                    # 性能优化：使用 list append 代替字符串拼接
                    ctx.reasoning_chunks.append(reasoning_delta)
                    _reasoning_batch += reasoning_delta
                    first = not reasoning_visible and bool(reasoning_delta.strip())
                    now = time.monotonic()
                    sparse = last_reasoning is not None and now - last_reasoning >= 0.012
                    last_reasoning = now
                    if first or sparse or len(_reasoning_batch) >= 20 or now - _reasoning_batch_time >= 0.035:
                        reasoning_visible |= first
                        _flush_reasoning_batch()
                chunk_count += 1
                _check_mem_diag()
                continue

            # ---------- 工具开始与结束共用调用 ID，允许只收到结束快照 ----------
            if etype in ("tool_call_begin", "tool_call_done"):
                # 📊 TTFT：纯工具调用（模型不吐正文/思考）的首个内容事件就是这里。
                # 漏记时该次调用只有 elapsed_ms 落盘，下游按「总耗时 − 首 token 延迟」
                # 算生成速度会把 prefill/排队时间全算进生成段（长上下文实测 8~35s），
                # 页脚吞吐量因此掉到个位数。工具调用首 chunk 即首 token。
                if ctx.last_ttft_ms <= 0.0:
                    try:
                        ctx.last_ttft_ms = round((time.monotonic() - ctx.llm_req_t0) * 1000, 1)
                    except Exception:
                        pass

                # 🔧 检测到 tool_calls 时，强制冲刷已积累的内容批处理缓冲
                # 避免：文本因不满 30 字符/80ms 阈值而滞留到流式结束才 emit，
                # 然后流结束立即进入工具执行，导致内容 signal 排队在工具 signal 之后，
                # 用户感知为"文本要等工具执行完才出现"
                _flush_content_batch()

                # 取事件字段（保持与原 chunk 形状一致：raw_id / tc_index / name / sig）
                raw_id = ev.tool_call_id or ""
                tc_index = ev.index if ev.index != -1 else None
                # thought_signature 直接从事件读取（原 self._extract_thought_signature(tc)）
                sig = ev.thought_signature or ""
                # 结束快照可能只带调用 ID 和参数，此时沿用开始事件的名称
                tool_name = ev.name or ""

                tc_id = None

                # 1. 优先用 raw_id 匹配现有 buffer
                if raw_id and raw_id in ctx.tool_calls_buffer:
                    tc_id = raw_id
                # 不同调用可能复用 index。新 ID 携带工具名时独立建表，
                # 只有缺失 ID 的后续片段才回退到 index（如 Qwen）。
                elif not raw_id and tc_index is not None:
                    tc_id = ctx.tool_calls_index_to_id.get(tc_index)

                # ⚠️ 关键修复（2026-06-25 qwen 工具永远卡在"接收参数中"）：
                # 修复前代码 `elif self._tool_calls_buffer: tc_id = next(reversed(...))`
                # 会把第二个 tool_call 的内容错合并到第一个 buffer，导致：
                # 1) 多 tool_call 并行时 name 互相覆盖
                # 2) Qwen 末尾 `id=""` 的孤立 chunk 被合并进已有 buffer
                # 新逻辑：找不到匹配 buffer 时，必须含 name 才创建新条目，避免孤立 buffer
                # 累积导致 tool_args_pending 永远 True、主循环死锁。
                if not tc_id:
                    # 必须含 name 才允许创建新 buffer（孤立 delta chunk 跳过）
                    if not tool_name:
                        chunk_count += 1
                        _check_mem_diag()
                        continue
                    # 用真实 id 作为 key（缺 id 时退化用 index）
                    tc_id = raw_id if raw_id else (f"index_{tc_index}" if tc_index is not None else None)
                    if not tc_id:
                        chunk_count += 1
                        _check_mem_diag()
                        continue

                if tc_id not in ctx.tool_calls_buffer:
                    ctx.tool_calls_buffer[tc_id] = {
                        "id": tc_id,
                        "type": "function",  # 原 getattr(tc, "type", "function")，chat/completions 固定
                        "function": {"name": "", "arguments": ""},
                    }
                    ctx.response_content_blocks.append(
                        {
                            "type": "tool_call_marker",
                            "tool_call_id": tc_id,
                        }
                    )
                    # 记录 index → id 映射（供后续 chunk 查找）
                    if tc_index is not None:
                        ctx.tool_calls_index_to_id[tc_index] = tc_id

                buffer = ctx.tool_calls_buffer[tc_id]
                # 🔧 Gemini thought_signature：必须随 tool call 透传，否则多轮工具调用会 400。
                # 签名可能出现在任意 delta（通常与 id+name 同片，也可能在 arguments 之后的独立片），
                # 这里每次 delta 都尝试提取并落到 buffer / _current_tool_calls。
                if sig:
                    buffer["thought_signature"] = sig
                    if tc_id in ctx.current_tool_calls:
                        ctx.current_tool_calls[tc_id]["thought_signature"] = sig

                if tool_name:
                    buffer["function"]["name"] = tool_name

                    # 收到 tool name 时立即添加到 _current_tool_calls（如果是新工具）
                    if tc_id not in ctx.current_tool_calls:
                        ctx.current_tool_calls[tc_id] = {
                            "id": tc_id,
                            "type": buffer.get("type", "function"),
                            "function": {
                                "name": tool_name,
                                "arguments": "",
                            },
                            "thought_signature": buffer.get("thought_signature"),
                        }

                    if (
                        tool_name
                        and tool_name not in ctx.DEFERRED_PREVIEW_TOOLS
                        and tc_id not in ctx.previewed_tool_call_ids
                    ):
                        ctx.previewed_tool_call_ids.add(tc_id)
                        # preview 阶段：arguments 可能还没接收完，显示 "加载中..." 而不是空 {}
                        preview_args = {"_status": "loading"}
                        if ctx.tool_start_callback:
                            ctx.tool_start_callback(tc_id, tool_name, preview_args, "preview")
                        else:
                            ctx.emit(
                                "tool_call_started",
                                tc_id,
                                tool_name,
                                preview_args,
                                "preview",
                            )

                # 非增量事件前已冲刷全部后缀。结束快照覆盖本调用的分片，空快照保留已收参数。
                if etype == "tool_call_done" and ev.arguments:
                    buffer["function"]["arguments"] = ev.arguments

                chunk_count += 1
                _check_mem_diag()
                continue

            # ---------- tool_args_delta：后续 chunk 仅 arguments（可能含 name / id 清空） ----------
            if etype == "tool_args_delta":
                # 🔧 同 tool_call_begin：出现 tool args 即强制冲刷内容批处理
                _flush_content_batch()

                raw_id = ev.tool_call_id or ""
                tc_index = ev.index if ev.index != -1 else None
                args_delta = ev.text or ""

                tc_id = None

                # 1. 优先用 raw_id 匹配现有 buffer
                if raw_id and raw_id in ctx.tool_calls_buffer:
                    tc_id = raw_id
                # 2. 否则用 index 映射回真实 id（处理 qwen 等 id 缺失场景）
                elif tc_index is not None and tc_index in ctx.tool_calls_index_to_id:
                    tc_id = ctx.tool_calls_index_to_id[tc_index]

                # ⚠️ 关键修复（同 tool_call_begin 分支）：找不到匹配 buffer 时，必须含 name 才创建
                # 注意：tool_args_delta 的 ev.name 通常为空（transport 不在 args 事件上带 name），
                # 因此 args_delta 默认跳过孤立 delta chunk（若上游顺序异常才允许基于 name fallback）
                if not tc_id:
                    if not args_delta:
                        chunk_count += 1
                        _check_mem_diag()
                        continue
                    # 缺 index_map 的晚期孤立 chunk 视为噪声跳过
                    chunk_count += 1
                    _check_mem_diag()
                    continue

                buffer = ctx.tool_calls_buffer[tc_id]

                function = buffer["function"]
                if len(function["arguments"]) <= _PREVIEW_ARGUMENT_LIMIT:
                    if args_delta:
                        function["arguments"] += args_delta
                    args_len = len(function["arguments"])
                else:
                    args_len = arguments.append_tail(tc_id, function, args_delta)
                name = function["name"]
                # 完整参数之后可能还有单独的空白包。原文照常保留，避免重新创建空计数器覆盖末帧。
                # 尚在 JSON 字符串中的空格则必须继续喂给原来的计数器。
                padding = tc_id not in line_counters and not args_delta.strip() and StreamingLineCounter.supports(name)
                if name and args_len and not padding:
                    # 短对象仅在可能闭合时预览。保留 buffer 到流结束，防止后续
                    # 片段被丢弃，或仅凭合法前缀就执行了写操作。
                    parsed_args = None
                    if (
                        args_len <= _PREVIEW_ARGUMENT_LIMIT
                        and args_delta
                        and function["arguments"].rstrip().endswith("}")
                    ):
                        try:
                            obj = json.loads(function["arguments"])
                            if isinstance(obj, dict):
                                parsed_args = obj
                        except ValueError:
                            pass

                    # 每个调用独立消费新增片段。节流只影响推送，最后一包不受时间门槛限制。
                    counter = line_counters.get(tc_id)
                    if counter is None and StreamingLineCounter.supports(name):
                        factory: Callable[[str], StreamingLineCounter | None] | None = getattr(
                            ctx, "make_line_counter", None
                        )
                        try:
                            counter = factory(name) if callable(factory) else None
                        except Exception as exc:
                            logger.debug(f"[StreamSink] 跳过快照预览 {name}: {type(exc).__name__}")
                        counter = line_counters[tc_id] = counter or StreamingLineCounter(name)
                    if counter is not None and parsed_args is None:
                        counter.feed(args_delta)
                    prev = ctx.last_progress_len.get(tc_id, 0)
                    now_ms = time.monotonic() * 1000.0
                    flush = counter is not None and counter.complete and args_len > prev
                    if (
                        parsed_args is not None
                        or flush
                        or should_emit_progress(prev, args_len, ctx.last_progress_ts.get(tc_id, 0.0), now_ms)
                    ):
                        if arguments.pending:
                            arguments.flush()
                        raw_args = function["arguments"]
                        ctx.last_progress_len[tc_id] = args_len
                        ctx.last_progress_ts[tc_id] = now_ms
                        snapshot = None
                        if counter is not None and (parsed_args is not None or flush):
                            snapshot = counter.snapshot_lines(parsed_args, raw_args)
                            line_counters.pop(tc_id, None)
                        if parsed_args is not None:
                            progress_args = parsed_args
                        else:
                            lines = snapshot or (counter.lines if counter is not None else (0, 0))
                            progress_args, _ = build_progress_payload(
                                name, raw_args, args_len, extract_partial_path(raw_args), lines, reuse_lines=True
                            )
                            ctx.last_est_len[tc_id] = args_len
                            ctx.last_line_est[tc_id] = lines
                        if snapshot is not None:
                            # 仅进度事件携带，绝不写回传给工具和模型的 arguments。
                            progress_args["_snapshot_lines"] = snapshot
                        ctx.emit("tool_args_updated", tc_id, name, progress_args)

                chunk_count += 1
                _check_mem_diag()
                continue

            # ---------- 未知事件：保留兼容行为 ----------
            chunk_count += 1
            _check_mem_diag()
            continue

        # =====================================================================
        # 流式结束后处理（一次性解析等待中的 tool args / token usage / 截断检测）
        # =====================================================================

        arguments.flush()
        # 非流式只结算一次。旧传输器可能仍直接提供原始响应对象。
        if not ctx.stream:
            batch.record(ctx)
            response = getattr(ctx, "response", None) or ctx.current_response
            usage = completion_usage or getattr(response, "usage", None)
            if usage:
                _record_usage(ctx, usage)
                total = (usage.get("total_tokens") if isinstance(usage, dict) else getattr(usage, "total_tokens", 0)) or 0
                ctx.accumulated_tokens += total
                # 实时通知外部（如 AutoLoop）更新 token 计数
                if ctx.token_update_callback and total > 0:
                    ctx.token_update_callback(total)
        # 冲刷剩余的 reasoning batch 和 content batch
        _flush_reasoning_batch()
        _flush_content_batch()

        # 性能优化：移除从 worker 线程调用的 processEvents()
        # 跨线程信号传递由 Qt 的 QueuedConnection 自动处理，无需手动 processEvents
        # QCoreApplication.processEvents()

        # 一次响应结束后不会再有属于本次调用的增量。把完整原文交给 worker
        # 统一校验、无损修复或按 ID 回错，禁止为等待同一参数再次请求模型。
        for tc_id, buffer in ctx.tool_calls_buffer.items():
            call = ctx.current_tool_calls.get(tc_id)
            if call is not None:
                call["function"]["arguments"] = buffer["function"]["arguments"] or "{}"
        ctx.tool_calls_buffer.clear()
        ctx.waiting_tool_params.clear()
        tool_calls_found = bool(ctx.current_tool_calls)

        # 流式结束后清理 index→id 临时映射（仅流处理期间需要）
        ctx.tool_calls_index_to_id = {}

        # 🛡️ 清除当前响应引用（已完成，不需要被 cancel 关闭）
        if ctx.current_response is not None:
            ctx.current_response = None

        # ========== 流式结束校验：识别服务端截断/过滤/异常空响应 ==========
        # 修复前：不检查 finish_reason，服务端截断被静默当「正常完成」，
        # 用户看到回复到一半无报错停止（工具调用迭代最易触达 max_tokens 截断）。
        # 注意：取消路径（_is_cancelled 分支 return (False, False)）不会走到这里；
        # 空迭代（无任何 chunk）保持原有行为（兼容测试 FakeEmptyResp），不误报。
        if not ctx.is_cancelled:
            if last_finish_reason == "cancelled":
                raise StreamInterruptedError("服务端已取消本次回复，已保留接收到的内容。")
            if last_finish_reason == "length":
                # max_tokens 截断：回复不完整，明确提示（保留已接收 partial）
                raise StreamInterruptedError(
                    "[输出截断] 模型回复被 max_tokens 上限截断（finish_reason=length），"
                    "回复内容不完整。请调大「最大Token」设置，或让模型分步输出。"
                )
            if last_finish_reason == "content_filter":
                raise StreamInterruptedError(
                    "[内容过滤] 模型回复被内容安全过滤器拦截（finish_reason=content_filter），"
                    "已接收内容保留。请调整提问或回复内容后重试。"
                )
            if saw_any_chunk and last_finish_reason in (None, "stop") and not tool_calls_found:
                # 收到了事件但没有任何输出内容（无 content、无 reasoning、无 tool_calls）：
                # 可能是服务端异常提前结束（如过载/代理断开但 HTTP 层正常结束）
                if not (ctx.response_chunks or ctx.response_content_blocks):
                    # 只检查是否存在非空推理块，避免在结束时额外拼接整段推理。
                    chunks = getattr(ctx, "reasoning_chunks", None)
                    has_reasoning = any(chunks) if chunks else bool(getattr(ctx, "reasoning_content", ""))
                    if not has_reasoning:
                        raise StreamInterruptedError(
                            "[空响应] 模型返回了空响应（未生成任何内容），可能是服务端过载或网络异常。请稍后重试。"
                        )

        # 🔧 修复：流式结束后立即回收临时对象（ChatCompletionChunk/Choice/Delta 链）
        # httpx+OpenAI 客户端在处理 900+ chunk 时创建大量临时 Python 对象，
        # 这些对象在此处已无引用，但 pymalloc arena 碎片仍然占用 RSS。
        # 主动 gc.collect() + Windows HeapCompact 可降低峰值 RSS。
        # 注意：仅在 MEM_DIAG 启用时才执行 gc.collect()，避免无条件 stop-the-world GC 阻塞 UI
        if ctx.mem_diag_enabled:
            freed_count = gc.collect()
            if freed_count > 100:
                logger.debug(f"[MEM] 流式结束 gc.collect() 释放了 {freed_count} 个对象")

        return (tool_calls_found, False)


def register(registry):
    """插件注册入口（stream_sinks 组件，runtime_component_loader 扫描调用）"""
    registry["model.stream.register"](OpenAIChatStreamSink())
