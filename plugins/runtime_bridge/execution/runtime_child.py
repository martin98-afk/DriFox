"""子任务的会话端口。保留委派范围、收件箱和检查点，执行交给所选运行时。"""

import copy
import json
import threading
import time

from ..contracts.loop_policy import LoopDecision, LoopState
from ..dependencies import agent_runtime_api, agent_runtime_registry_api, inference, selection_api


def run_child(task, messages, tools, llm_config):
    driver = getattr(task, "_runtime_driver", None) or agent_runtime_registry_api.resolve_runtime(None)
    sid = str(getattr(task, "_task_session_id", "") or "")
    store = getattr(task, "thread_store", None)
    history = list(messages)
    task._vision_session_ids = task._collect_vision_session_ids(history)
    task._end_turn_requested = False
    # 检查点前保留图片恢复与回收语义。纯文本等运行时给出实际请求后再序列化。
    if task._scan_vision_refs(history):
        task._serialize_for_api(history)
    if store is not None:
        store.checkpoint(task.task_id, history)

    limit = task._resolve_round_limit()
    window = selection_api.ContextWindow(llm_config)
    schemas = [t.get("function", t) for t in tools or ()]
    allowed = {fn["name"] for fn in schemas}
    calls = {}
    batch = {}
    batch_lock = threading.Lock()
    used = set()
    queue = []
    done = threading.Event()
    error = answer = ""
    rounds = 0
    summary = False

    def close(reason=""):
        nonlocal error
        if not done.is_set():
            error = reason
            done.set()

    def cancelled():
        return task._is_cancelled or done.is_set()

    def emit(event):
        nonlocal answer
        if cancelled():
            return
        task._last_activity_time = time.time()
        kind = event["type"]
        if kind == "assistant":
            answer = event.get("text", "")
            row = dict(role="assistant", content=answer)
            if reasoning := event.get("reasoning"):
                row["reasoning_content"] = reasoning
                task._add_log("thinking", reasoning)
                task.thinking_received.emit(task.task_id, reasoning)
            if answer:
                task._add_log("ai_response", answer)
            batch.clear()
            for item in event.get("calls", ()):
                cid = item["id"]
                if not cid or cid in calls or cid in used:
                    raise ValueError("子任务工具调用标识重复")
                batch[cid] = None
                calls[cid] = (item["name"], copy.deepcopy(item["arguments"]))
                row.setdefault("tool_calls", []).append(
                    dict(
                        id=cid,
                        type="function",
                        function=dict(name=item["name"], arguments=json.dumps(item["arguments"], ensure_ascii=False)),
                    )
                )
            history.append(row)
        elif kind == "result":
            cid = event["id"]
            name, _ = calls[cid]
            row = dict(role="tool", tool_call_id=cid, name=name, success=event["ok"], content=event["text"])
            if grant := getattr(task, "_runtime_grant", None):
                from .runtime_audit import result

                result(grant.audit, cid, name, event["ok"], event["text"])
            # 审计可并发，完成标记与结果必须同时发布，避免检查点写入空占位。
            with batch_lock:
                batch[cid] = row
                calls.pop(cid)
                if calls:
                    return
                history.extend(batch.values())
                batch.clear()
        else:
            return
        if store is not None and not calls:
            store.checkpoint(task.task_id, history)

    def invoke(cid, name, args):
        if cancelled() or summary or name not in allowed or cid in used or calls.get(cid) != (name, args):
            return {"ok": False, "content": "子任务调用不在本次授权范围内"}
        used.add(cid)
        row = task._call_child_tool({"id": cid, "type": "function", "function": {"name": name, "arguments": args}})
        if row is None:
            while task._pending_answer is None and not cancelled():
                done.wait(0.1)
            text, task._pending_answer = task._pending_answer, None
            return dict(ok=not cancelled(), content=text or "")
        return dict(
            ok=row.get("success", True),
            content=row.get("content", ""),
            end_turn=task._end_turn_requested and not task._parent_questions,
        )

    def pending():
        if cancelled() or calls:
            return []
        start = len(history)
        history.extend(queue)
        queue.clear()
        if store is not None:
            if task._parent_questions:
                task._await_parent_answers(history)
                task._end_turn_requested = False
            task._consume_thread_input(history)
        return history[start:]

    def hook(event, data):
        nonlocal rounds, summary
        if event == "PreAssistantMessage":
            if not task._wait_if_paused():
                raise InterruptedError("子任务已取消")
            rounds += 1
            if summary:
                raise RuntimeError("子任务已达到最大轮数")
            if limit is not None and rounds > limit:
                if task._loop_policy().should_continue(LoopState(round_count=rounds)) is not LoopDecision.CONTINUE:
                    summary = True
                    queue.append(dict(role="user", content=task._final_summary_prompt()))
        if event in ("PreToolUse", "PostToolUse"):
            from ..dependencies import tool_hooks

            fn = tool_hooks.ToolHooks(task.tool_resources).runtime_hook
            name, args = calls[data["id"]]
            from ..dependencies import hook_policy_api

            PreToolUseEvent = hook_policy_api.PreToolUseEvent
            PostToolUseEvent = hook_policy_api.PostToolUseEvent

            fields = dict(tool_call_id=data["id"], tool_name=name, current_role="subagent", is_subagent_call=True)
            ev = (
                PreToolUseEvent(tool_args=args, **fields)
                if event == "PreToolUse"
                else PostToolUseEvent(tool_result=data.get("content"), success=data.get("ok", False), **fields)
            )
            if task._should_run_hook(ev):
                return fn(event, name, copy.deepcopy(args), sid, data, queue, context=fields)
        elif event in ("PreAssistantMessage", "PostAssistantMessage", "Stop"):
            current = history.copy()
            task._trigger_hook_sync(event, current, extra_context=data)
            queue.extend(current[len(history) :])
        return {}

    def complete(current, schemas):
        nonlocal llm_config
        llm_config = task.llm_config = window.refresh(llm_config)
        from .runtime_audit import active_turn

        try:
            task._set_api_messages_cache(task._serialize_for_api(current).messages)
            with active_turn.set(session):
                text, raw, reasoning = task._make_api_call(current, None if summary else tools, llm_config)
        finally:
            # 每次请求都由所选运行时提供独立历史；传输失败也不能驻留整轮副本。
            task._invalidate_api_cache()
            task._revoke_vision_after_send(current)
        found = []
        for item in raw or ():
            fn = item["function"]
            args = fn.get("arguments") or {}
            found.append(
                dict(id=item["id"], name=fn["name"], arguments=json.loads(args) if isinstance(args, str) else args)
            )
        return dict(text=text or "", calls=found, reasoning=reasoning or "", usage={})

    root = getattr(task.tool_resources, "_resolve_session_workdir", None)
    config = dict(
        session_id=sid,
        turn_id=task.task_id,
        temporary=getattr(task, "_runtime_temporary", True),
        messages=copy.deepcopy(history) or [dict(role="user", content=task.task_description)],
        cwd=str(root(sid) or "") if callable(root) else "",
        tools=schemas,
        native=[],
        state={},
        role="subagent",
    )
    if grant := getattr(task, "_runtime_grant", None):
        config["grant"] = grant
    services = agent_runtime_api.RuntimeServices(
        emit,
        invoke,
        lambda *_: dict(ok=False, content="子任务需要委派授权"),
        cancelled,
        lambda: inference.model_info(llm_config),
        complete,
        pending,
        close,
        hook,
    )
    session = driver.create_session(config, services)
    try:
        session.start()
        while not done.wait(0.1):
            if task._is_cancelled:
                session.interrupt()
                return ""
        if error and not task._is_cancelled:
            raise RuntimeError(error)
        return "" if task._is_cancelled else answer
    finally:
        session.dispose()
