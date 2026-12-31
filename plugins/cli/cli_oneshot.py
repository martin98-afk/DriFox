"""单轮 CLI，复用桌面聊天引擎的工具与会话格式。"""
import hashlib
import json
import sys
import tempfile
from pathlib import Path

from contextlib import contextmanager

from .dependencies import dispatch


@contextmanager
def _resume_lock(session_id):
    """文件由进程持锁。即使中途退出也会随文件描述符释放。"""
    if not session_id:
        yield
        return
    name = hashlib.sha256(session_id.encode()).hexdigest()
    path = Path(tempfile.gettempdir()) / f"drifox-cli-{name}.lock"
    with path.open("a+b") as lock:
        try:
            if sys.platform == "win32":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("另一个 CLI 正在续跑该会话") from exc
        yield


def run_oneshot(backend, args):
    with _resume_lock(args.resume):
        return _run_turn(backend, args)


def _run_turn(backend, args):
    from .dependencies import chat_session
    from .dependencies import storage as _storage_service

    prompt = args.oneshot
    validator = None
    if args.output_schema:
        from jsonschema.validators import validator_for
        from referencing import Registry

        schema = json.loads(Path(args.output_schema).read_text(encoding="utf-8-sig"))
        cls = validator_for(schema)
        cls.check_schema(schema)
        validator = cls(schema, registry=Registry())
        prompt += "\n最终回复请输出符合以下 JSON Schema 的 JSON 值。\n" + json.dumps(schema, ensure_ascii=False)

    storage = backend.get_session_storage()
    source = args.resume or args.fork
    record = {}
    if source:
        # 完整读取失败可能只返回 None，不能退回轻量消息继续写入。
        complete = isinstance(storage, _storage_service.SessionFullReadCapability)
        record = storage.get_full_session(source) if complete else storage.get(source)
        if not record:
            raise ValueError(f"未找到会话 {source} 或无法完整读取历史")
        data = dict(record)
        if not complete and callable(full := getattr(storage, "get_full_messages", None)):
            # 旧插件可能用空列表表示读取失败，完整历史至少应包含预览中的消息。
            data["messages"] = full(source)
        messages, preview = data.get("messages"), record.get("messages")
        if (
            not isinstance(messages, list)
            or (not messages and record.get("message_count"))
            or (isinstance(preview, list) and len(messages) < len(preview))
        ):
            raise ValueError(f"无法完整读取会话 {source} 的历史")
        if args.fork:
            data["session_id"] = backend.get_current_session().session_id
        backend.set_current_session(chat_session.ChatSession.from_dict(data))

    session = backend.get_current_session()
    sid = session.session_id
    chunks = []
    calls = []
    error = None
    finished = False
    final = ""
    machine = args.json or args.jsonl

    def event(kind, **values):
        if args.jsonl:
            print(json.dumps({"type": kind, "session_id": sid, **values}), file=args.output, flush=True)

    journal = isinstance(storage, _storage_service.SessionStreamCapability)

    def persist():
        nonlocal error
        data = {**record, **session.to_dict(consolidated=False)}
        data["worktree_path"] = str(Path(args.workdir or ".").resolve())
        if not storage.save(data):
            error = error or "保存会话失败"

    def updated(messages):
        session.set_messages(messages, preserve_compaction=True)
        if journal:
            persist()

    def append_piece(field, piece):
        nonlocal error
        if journal and piece and not storage.append_stream_part(sid, field, piece, "", ""):
            error = error or "保存流式消息失败"

    def reasoning(piece):
        append_piece("reasoning_content", piece)
        if not machine:
            print(piece, end="", file=sys.stderr)

    def content(chunk):
        append_piece("content", chunk)
        chunks.append(chunk)
        event("text.delta", text=chunk)
        if not machine:
            print(chunk, end="", file=args.output, flush=True)

    def tool_started(call_id, name, arguments, round_id=None):
        calls.append({"name": name, "arguments": arguments})
        event("tool.started", call_id=call_id, name=name, arguments=arguments)
        if not machine:
            print(f"\n工具 {name}", file=sys.stderr)

    def tool_finished(call_id, name, arguments, result):
        success = result.get("success", True) if isinstance(result, dict) else getattr(result, "success", True)
        event("tool.finished", call_id=call_id, name=name, success=success)

    def done(response):
        nonlocal finished, final
        if not finished:
            final = response or "".join(chunks)
            finished = True

    def failed(message):
        nonlocal error
        if not finished:
            error = error or str(message) or "引擎未返回错误详情"
            done("")

    backend.set_all_callbacks({
        "content_received": content,
        "reasoning_content_received": reasoning,
        "user_added": lambda _: persist() if journal else None,
        "messages_updated": updated,
        "tool_call_started": tool_started,
        "tool_result_received": tool_finished,
        "stream_finished": done,
        "error": failed,
        "question_asked": lambda *_: backend.provide_question_answer("N/A"),
        "permission_approval_requested": lambda call_id, *_: backend.deny_tool_permission(call_id, "非交互式运行"),
    })
    event("turn.started")
    previous = getattr(session, "checkpoint_tools", False)
    if journal:
        session.checkpoint_tools = True
    try:
        if not backend.send_message_to_engine(prompt):
            failed("无法发送消息")
        if not finished:
            dispatch.wait_for(lambda: finished)
    finally:
        if journal:
            session.checkpoint_tools = previous
    if not error and validator is not None:
        try:
            validator.validate(json.loads(final))
        except Exception as exc:
            error = f"最终输出不符合 JSON Schema：{exc}"
    persist()
    failure = {}
    if error:
        # 错误事件沿用 str 契约，结构化原因仅识别引擎保留的前缀。
        for code in ("timeout", "budget_exhausted", "loop_stalled"):
            if error.startswith(f"[{code}] "):
                failure["reason"] = code
                break
        event("turn.failed", error=error, **failure)
    else:
        event("turn.completed", content=final)
    if args.json:
        print(json.dumps({"content": "".join(chunks) or final, "tool_calls": calls, "error": error,
                          "session_id": sid, **failure}, ensure_ascii=False, indent=2), file=args.output)
    elif not machine:
        print(file=args.output)
    if error:
        print(error, file=sys.stderr)
    return int(error is not None)
