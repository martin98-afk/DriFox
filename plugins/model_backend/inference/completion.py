"""面向插件的无工具补全。调用方提供配置查询，模型服务不访问窗口或会话对象。"""

from collections.abc import Callable
from typing import Any

from loguru import logger


def _worker_completion(start, cfg, prompt, options, cancelled, notify, preview):
    """同步接口只供插件后台线程使用。单向回执按顺序交回原调用线程，取消不做反向轮询。"""
    import queue
    import time

    from drifox_zero.application import notification

    events = queue.SimpleQueue()
    # 连接断开或租约被撤销时也必须结束等待，给重试和 SDK 冷启动预留时间。
    deadline = time.monotonic() + max(1.0, float(options["timeout"])) * (2 if options["retry_transient"] else 1) + 10
    stop = start(
        cfg,
        prompt,
        options,
        notification(lambda text: events.put((True, text))),
        notification(lambda event: events.put((False, event))) if preview else None,
    )
    finished = False
    try:
        while not cancelled() and time.monotonic() < deadline:
            try:
                finished, value = events.get(timeout=0.1)
            except queue.Empty:
                continue
            if finished:
                return "" if cancelled() else value
            notify(**value)
        return ""
    finally:
        if not finished:
            stop()


def completion_for(resolve: Callable[[str, str], tuple[dict, str]], *, worker=None):
    """model.complete：用当前/指定模型做一次性补全，返回完整文本。

    不带工具，不自动读取历史。调用方可显式传入纯文本 history，供插件做「要一段模型输出、不需要完整对话栈」的
    轻量调用（超时代答 / 文本改写 / 看图问答），免去自己拼 client。
    ``prompt`` 支持纯文本与 OpenAI content blocks（多模态）两种形态。

    请求头经 resolve_extra_headers 统一组装：OpenCode 等网关要求每个请求
    携带会话标识（x-opencode-session），缺头即 400 MissingSessionID。插件
    自建 client 拿不到这一层（sdk 只暴露裸的 build_openai_client），故收口
    到能力面。失败只记日志并返回空串，不向插件抛异常（能力面统一语义）。
    """

    def complete(
        prompt: Any,
        model_query: str = "",
        system: str = "",
        temperature: float = 0.3,
        max_tokens: int = 2000,
        timeout: float = 60.0,
        session_id: str = "",
        *,
        history: list[dict] | None = None,
        cancelled: Callable[[], bool] | None = None,
        retry_transient: bool = False,
        on_progress: Callable[[dict], None] | None = None,
    ) -> str:
        """prompt 两种形态：

        - ``str``：纯文本，内部包成单条 text content
        - ``list``：OpenAI content blocks 原样透传（多模态：text + image_url）。
          图片由调用方自己转 data URL / 公网 URL，宿主不代转。
        """
        is_cancelled = cancelled or (lambda: False)

        def notify(**event):
            if on_progress is not None and not is_cancelled():
                try:
                    on_progress(event)
                except Exception:
                    # 预览失败不能令网络层重复发送请求。
                    logger.debug("[Capability] model.complete 进度回调失败")

        preview_started = False

        def preview(stream):
            nonlocal preview_started
            # 和最终聚合器消费同一条流，正文之外的事件只交给聚合器。
            try:
                if preview_started:
                    notify(reset=True)
                preview_started = True
                thinking = False
                for event in stream:
                    if event.type == "reasoning_delta" and not thinking:
                        thinking = True
                        notify(phase="reasoning")
                    if event.type == "content_delta" and event.text:
                        notify(delta=event.text)
                    yield event
            finally:
                close = getattr(stream, "close", None)
                if callable(close):
                    close()

        if is_cancelled():
            return ""
        if worker is not None:
            import threading

            # 同步补全需要桌面线程接收回执。错误的调用线程不能阻塞自身。
            if threading.current_thread() is threading.main_thread():
                logger.warning("请从插件后台线程调用 model.complete")
                return ""
        if isinstance(prompt, str):
            text = prompt.strip()
            if not text:
                return ""
            user_content: Any = text
        elif isinstance(prompt, (list, tuple)):
            user_content = list(prompt)
            if not user_content:
                return ""
        else:
            logger.warning(
                f"[Capability] model.complete prompt 需为 str 或 content blocks 列表，收到 {type(prompt).__name__}"
            )
            return ""
        try:
            cfg, session_id = resolve(model_query, session_id)
            if not cfg:
                notify(error="configuration")
                return ""
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Capability] model.complete 取模型配置失败: {type(e).__name__}")
            notify(error="configuration")
            return ""
        model_name = str(cfg.get("模型名称") or cfg.get("model") or "")
        base_url = str(cfg.get("API_URL") or "")
        if not model_name or not base_url:
            logger.warning("[Capability] model.complete 模型配置不完整（缺模型名或 API_URL）")
            notify(error="configuration")
            return ""
        messages = []
        if system:
            messages.append({"role": "system", "content": str(system)})
        for row in history or ():
            if not isinstance(row, dict) or row.get("role") not in ("user", "assistant"):
                return ""
            content = row.get("content")
            if not isinstance(content, str) or not content.strip():
                return ""
            messages.append({"role": row["role"], "content": content})
        messages.append({"role": "user", "content": user_content})
        if is_cancelled():
            return ""
        if worker is not None:
            options = dict(
                system=system,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout=timeout,
                session_id=session_id,
                history=messages[1 if system else 0 : -1],
                retry_transient=retry_transient,
            )
            try:
                return _worker_completion(
                    worker, cfg, user_content, options, is_cancelled, notify, on_progress is not None
                )
            except Exception as exc:
                # 不在桌面重新发起请求，避免重复计费和把模型 SDK 引入 Qt 的对象图。
                logger.warning(f"模型执行端不可用 {type(exc).__name__}")
                notify(error="unknown")
                return ""
        try:
            from ..contracts.request_control import RequestControl
            from ..core.modelmeta.provider_profile import resolve_extra_headers
            from ..dependencies import context_policy_api, http_client
            from .request import completion_target, isolated_completion

            # 轻量补全不继承主对话的深度思考预算。保留普通 Chat 的 SDK 路径和多模态参数。
            cfg = {**cfg, "模型名称": model_name, "温度": temperature, "思考模式": False}
            target = completion_target(cfg)
            attempts = 2 if retry_transient else 1
            if on_progress is not None and target in (None, "openai_chat"):
                # 预览沿用已注册的 Chat 流和模型参数。精简宿主未启用传输插件时仍可返回完整正文。
                from ..registries.transport_registry import TransportRegistry

                target = TransportRegistry.get_instance().resolve("openai_chat")
            if target is not None and target != "openai_chat":
                with isolated_completion(
                    cfg,
                    session_id,
                    is_cancelled,
                    timeout=timeout,
                    attempts=attempts,
                    raise_on_failure=True,
                    target=target,
                    stream_guard=preview if on_progress is not None else None,
                ) as generate:
                    return generate(context_policy_api.SummaryRequest(messages, max_tokens))

            client = http_client.build_openai_client(
                api_key=str(cfg.get("API_KEY", "") or ""),
                base_url=base_url,
                timeout=timeout,
                extra_headers=resolve_extra_headers(cfg, session_id),
            )

            def generate_chat():
                return http_client.chat_completion_text(
                    client,
                    model=model_name,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )

            try:
                with RequestControl(is_cancelled, timeout, attempts=attempts).activate():
                    if not retry_transient:
                        return generate_chat()
                    from .error_handler.retry_helper import create_api_call_with_retry

                    return create_api_call_with_retry(
                        client, generate_chat, max_retries=attempts, retry_delay=0.5, cancel_check=is_cancelled
                    )
            finally:
                # 每次代答都新建 client，不关就按调用次数泄连接池
                try:
                    client.close()
                except Exception:  # noqa: BLE001 — 关闭失败不影响返回值
                    pass
        except Exception as e:  # noqa: BLE001 - 代答失败由调用方降级
            if not is_cancelled():
                from .error_handler.retry_helper import classify_error
                from ..contracts.stream_sink import StreamInterruptedError
                from .request import summary_failure_reason

                failure = classify_error(e)
                code = failure.reason.value if failure else "unknown"
                if isinstance(e, StreamInterruptedError) and summary_failure_reason(e) == "output_limit":
                    code = "output_limit"
                elif getattr(e, "status_code", None) == 402:
                    code = "billing"
                logger.warning(f"[Capability] model.complete 调用失败（{model_name}）: {code} ({type(e).__name__})")
                notify(error=code)
            return ""

    return complete
