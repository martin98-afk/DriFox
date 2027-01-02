# -*- coding: utf-8 -*-
"""负责子任务派发、线程控制、归档和回信。

运行时通过能力池取得父会话连接、执行器和存储。界面只订阅进度与审批事件。
"""

import ast
import time
import uuid
from concurrent.futures import Future
from contextlib import ExitStack
from weakref import proxy
from functools import partial, wraps
from typing import Any, Callable, Dict, List, Optional

import orjson
from drifox_zero.sdk import MODEL_TIERS, ToolResult, normalize_model_profiles, use
from loguru import logger
from drifox_zero.sdk import MainTimer, ServiceEvent, is_main_thread

legacy_tasks = use("service.session_storage:legacy_tasks")
create_executor = use("service.runtime_service:create_executor")

SubAgentExecutor = use("service.runtime_service:delegation").SubAgentExecutor

# [H5-2] 归档内存 result 上限：DB（storage.db）优先存全文，UI 读取走 DB；
# 内存归档仅作 DB 写失败时的回退与近期查询缓存。32KB 上限防 200 条
# _finished_tasks 常驻膨胀（T13 实测重度 793MB/窗口）。
_ARCHIVED_RESULT_MAX_CHARS = 32 * 1024

# [H5-3] 注入父对话上下文的 result 上限：长子智能体结果全量注入会灌爆主
# 对话上下文（独立于内存的功能缺陷），16KB 足够还原结论，超长内容应由
# 子任务落盘后用 read 取回。
_INJECTED_RESULT_MAX_CHARS = 16 * 1024


def _tool_payload(raw):
    """历史工具消息既有 JSON，也有 Python 字典的文本表示。"""
    if isinstance(raw, str):
        try:
            raw = orjson.loads(raw)
        except orjson.JSONDecodeError:
            try:
                raw = ast.literal_eval(raw)
            except (SyntaxError, ValueError, RecursionError):
                return {}
    return raw if isinstance(raw, dict) else {}


def _queried_finals(message, finals):
    if message.get("name") != "subagent_status" or not message.get("tool_call_id") or not message.get("success", True):
        return
    content = message.get("content")
    # 大输出可能已落盘或被裁剪。无法证实已完整送达时，保留原始投递。
    if isinstance(content, str) and (len(content) > 256 * 1024 or not any(tid in content for tid in finals)):
        return
    tasks = _tool_payload(content).get("tasks")
    if not isinstance(tasks, list):
        return
    for task in tasks:
        if not isinstance(task, dict) or task.get("status") != "finished":
            continue
        event = finals.get(str(task.get("task_id") or ""))
        if event and task.get("result") and task["result"] == event["body"]:
            yield event["event_id"]


def _dispatch_receipts(messages, thread_id, turn_id=""):
    """定位主对话中真实派发的轮次，保留用户轮次和工具调用 ID 供来源核验。

    兼容两代派发工具名：``subagent``（现行）与 ``subagent_para``（历史消息）。
    """
    user_turn = ""
    receipts = {}
    for msg in messages:
        if msg.get("role") == "user" and msg.get("_turn_id"):
            user_turn = msg["_turn_id"]
        if not user_turn or msg.get("role") != "tool" or not msg.get("success", True):
            continue
        if msg.get("name") not in {"subagent", "subagent_para", "subagent_thread", "subagent_reply"} or not msg.get(
            "tool_call_id"
        ):
            continue
        data = msg.get("content")
        if isinstance(data, str) and thread_id not in data:
            continue
        data = _tool_payload(data)
        if not isinstance(data.get("task_ids"), list):
            continue
        if (
            msg["name"] in ("subagent", "subagent_para")
            and isinstance(data.get("thread_ids"), list)
            and thread_id in data["thread_ids"]
        ):
            dispatched = thread_id
        elif msg["name"] in {"subagent_thread", "subagent_reply"} and data.get("thread_id") == thread_id:
            dispatched = data.get("turn_id")
        else:
            continue
        if isinstance(dispatched, str) and dispatched in data["task_ids"] and (not turn_id or turn_id == dispatched):
            receipts[dispatched] = (user_turn, msg["tool_call_id"])
    return receipts


def _cap_text(text, limit, tag):
    """超长字符串截断并附原长标记（非字符串/短文本原样返回）。"""
    if isinstance(text, str) and len(text) > limit:
        return text[:limit] + f"\n…（{tag}已截断，全文 {len(text)} 字符）"
    return text


class _BoundedTaskDict(dict):
    """任务归档按插入顺序淘汰，后写入的回调不能被随机挤出。"""

    def __init__(self, maxlen: int = 200):
        super().__init__()
        self._maxlen = maxlen

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        while len(self) > self._maxlen:
            self.pop(next(iter(self)), None)


class _RecentTaskIds(_BoundedTaskDict):
    """仅作近期回调的快速去重，历史任务是否已落库以数据库为准。"""

    def __init__(self):
        super().__init__(maxlen=512)

    def add(self, task_id):
        self[task_id] = None


class SubAgentTaskStore:
    """任务日志持久化（插件自有表 ``plugin_system_subagent_task``）。

    与宿主 SessionStore 解耦：表在插件命名空间内（经 ``storage.db`` 受限代理），
    主程序不再需要暴露子智能体存储方法。
    """

    TABLE_SUFFIX = "task"

    def __init__(self, db: Any):
        self._db = db
        self._table = db.table(self.TABLE_SUFFIX) if db is not None else ""
        self._events = db.table("agent_events") if db is not None else ""
        self._ready = False
        self._warned = False

    def ensure(self, *, extra_schema=()) -> bool:
        if self._ready and not extra_schema:
            return True
        if self._db is None:
            if not self._warned:
                logger.warning("[SubAgentManager] storage.db 不可用，任务日志不落库")
                self._warned = True
            return False
        statement = (
            f"CREATE TABLE IF NOT EXISTS {self._table} ("
            "task_id TEXT PRIMARY KEY, agent_name TEXT, task_description TEXT, "
            "session_id TEXT, status TEXT, result TEXT, error TEXT, logs TEXT, "
            "summary TEXT, created_at TEXT, updated_at TEXT)"
        )
        if extra_schema:
            ok, _ = self._db.ensure_schema((statement, *extra_schema))
        else:
            ok, _ = self._db.execute(statement)
        self._ready = bool(ok)
        return self._ready

    def _write(self, sql: str, params: tuple = ()):
        immediate = getattr(self._db, "execute_immediate", None)
        execute = immediate if callable(immediate) else self._db.execute
        return execute(sql, params)

    @staticmethod
    def _now() -> str:
        from datetime import datetime

        return datetime.now().isoformat()

    def save(
        self,
        task_id: str,
        agent_name: str,
        task_description: str,
        status: str = "running",
        result: Optional[str] = None,
        error: Optional[str] = None,
        logs: Optional[List[Dict]] = None,
        summary: Optional[Dict] = None,
        session_id: str = "",
        *,
        event_logs: bool = False,
    ) -> bool:
        """任务表只保存状态和摘要。持久线程的日志由事件表提供，旧任务仍兼容 JSON。"""
        if not self.ensure():
            return False
        now = self._now()
        ok, err = self._write(
            f"INSERT INTO {self._table} (task_id, agent_name, task_description, session_id, status, "
            "result, error, logs, summary, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(task_id) DO UPDATE SET agent_name=excluded.agent_name, "
            "task_description=excluded.task_description, session_id=excluded.session_id, "
            "status=excluded.status, result=excluded.result, error=excluded.error, "
            "logs=excluded.logs, summary=excluded.summary, updated_at=excluded.updated_at "
            "WHERE agent_name IS NOT excluded.agent_name OR task_description IS NOT excluded.task_description "
            "OR session_id IS NOT excluded.session_id OR status IS NOT excluded.status OR result IS NOT excluded.result "
            "OR error IS NOT excluded.error OR logs IS NOT excluded.logs OR summary IS NOT excluded.summary",
            (
                task_id,
                agent_name or "",
                task_description or "",
                session_id or "",
                status or "",
                result or "",
                error or "",
                None if event_logs else orjson.dumps(list(logs or ()), option=orjson.OPT_SORT_KEYS).decode(),
                orjson.dumps(summary or {}, option=orjson.OPT_SORT_KEYS).decode(),
                now,
                now,
            ),
        )
        if not ok:
            logger.warning(f"[SubAgentManager] 任务落库失败 {task_id}: {err}")
        return ok

    def update_status(
        self,
        task_id: str,
        status: str,
        result: Optional[str] = None,
        error: Optional[str] = None,
        logs: Optional[List[Dict]] = None,
        summary: Optional[Dict] = None,
        *,
        event_logs: bool = False,
    ) -> bool:
        """未传入的字段不覆盖。重复提交成功返回，但不刷新 updated_at。"""
        if not self.ensure():
            return False
        values = {"status": status or ""}
        if event_logs:
            values["logs"] = None
        elif logs is not None:
            values["logs"] = orjson.dumps(list(logs), option=orjson.OPT_SORT_KEYS).decode()
        if summary is not None:
            values["summary"] = orjson.dumps(summary, option=orjson.OPT_SORT_KEYS).decode()
        if result is not None:
            values["result"] = result
        if error is not None:
            values["error"] = error
        sets = ", ".join(f"{key}=?" for key in values)
        changes = " OR ".join(f"{key} IS NOT ?" for key in values)
        ok, affected = self._write(
            f"UPDATE {self._table} SET {sets},updated_at=? WHERE task_id=? AND ({changes})",
            (*values.values(), self._now(), task_id, *values.values()),
        )
        if not ok:
            logger.warning(f"[SubAgentManager] 任务状态落库失败 {task_id}: {affected}")
            return False
        if not affected and not self._db.query(f"SELECT 1 FROM {self._table} WHERE task_id=?", (task_id,)):
            logger.warning(f"[SubAgentManager] 零行更新（行不存在或已被并发清除）task_id={task_id} status={status}")
            return False
        return True

    def get(self, task_id: str) -> Optional[Dict]:
        if not self.ensure():
            return None
        rows = self._db.query(f"SELECT * FROM {self._table} WHERE task_id = ?", (task_id,))
        return self._row_to_task(rows[0]) if rows else None

    def get_for_session(self, session_id, task_id):
        """在读取归档日志前先以数据库中的会话归属做限制；不按任意 ID 查询。"""
        if not self.ensure():
            return None
        rows = self._db.query(
            f"SELECT * FROM {self._table} WHERE session_id=? AND task_id=?",
            (session_id, task_id),
        )
        return self._row_to_task(rows[0]) if rows else None

    def presentation_rows(self, session_id, threads):
        """按归属获取最近 64 条展示记录，不解码日志、正文和执行器完整摘要。"""
        if not self.ensure():
            return []
        source = f"{self._table} t"
        status, thread = "t.status", "t.task_id"
        if threads is not None and getattr(threads, "db", None) is self._db:
            threads.ensure()
            source += f" LEFT JOIN {threads.turns} a ON a.turn_id=t.task_id AND a.session_id=t.session_id"
            status = "COALESCE(a.status,t.status)"
            thread = "COALESCE(a.thread_id,t.task_id)"
        return self._db.query(
            f"SELECT t.task_id,t.agent_name,t.task_description,t.session_id,{status} AS status,"
            f"{thread} AS thread_id FROM {source} WHERE t.session_id=? "
            "ORDER BY t.updated_at DESC,t.task_id DESC LIMIT 64",
            (session_id,),
        )

    def status_rows(self, task_ids, threads, with_result):
        """按派发 ID 一次读取状态。跳过历史日志及流式片段，轮次状态优先于任务表。"""
        if not self.ensure():
            return {}
        source = f"{self._table} t"
        status = "t.status"
        if threads is not None:
            threads.ensure()
            source += f" LEFT JOIN {threads.turns} a ON a.turn_id=t.task_id AND a.session_id=t.session_id"
            status = "COALESCE(a.status,t.status)"
        fields = ("summary", "result", "error") if with_result else ("summary",)
        columns = "CAST(t.summary AS BLOB) AS summary" + (",t.result,t.error" if with_result else "")
        slots = ",".join("?" for _ in task_ids)
        small = ""
        if len(task_ids) > 1:
            # 旧摘要也可能内嵌完整结果。限制整批传入 Python 的字节，长记录按需单读。
            size = "+".join(f"ifnull(length(CAST(t.{name} AS BLOB)),0)" for name in fields)
            small = f" AND {size}<={_INJECTED_RESULT_MAX_CHARS}"
        rows = self._db.query(
            f"SELECT t.task_id,t.agent_name,{columns},{status} AS status FROM {source} "
            f"WHERE t.task_id IN ({slots}){small}",
            tuple(task_ids),
        )
        return {row["task_id"]: row for row in rows}

    def latest_for_session(self, session_id: str) -> Optional[Dict]:
        """该会话最近更新的任务（会话卡显示时恢复内容用）。"""
        if not self.ensure() or not session_id:
            return None
        rows = self._db.query(
            f"SELECT * FROM {self._table} WHERE session_id = ? ORDER BY updated_at DESC LIMIT 1",
            (session_id,),
        )
        return self._row_to_task(rows[0]) if rows else None

    def clear_old(self, days: int = 7) -> int:
        if not self.ensure():
            return 0
        from datetime import datetime, timedelta

        cutoff = (datetime.now() - timedelta(days=days)).isoformat()
        ok, count = self._db.execute(f"DELETE FROM {self._table} WHERE updated_at < ?", (cutoff,))
        return int(count) if ok and isinstance(count, int) else 0

    @staticmethod
    def _load(raw: Any, default: Any) -> Any:
        if isinstance(raw, (str, bytes)):
            try:
                raw = orjson.loads(raw)
            except orjson.JSONDecodeError:
                return default
        return raw if isinstance(raw, type(default)) else default

    def _row_to_task(self, row: Dict) -> Dict:
        logs = self._load(row.get("logs"), [])
        if row.get("logs") is None:
            # 只读取执行器写入的运行日志，排除控制事件和追问输入。
            entries = self._db.query(
                f"SELECT payload FROM {self._events} WHERE turn_id=? AND kind NOT IN ('status','input') "
                "ORDER BY seq DESC LIMIT 200",
                (row.get("task_id", ""),),
            )
            logs = [self._load(item["payload"], {}) for item in reversed(entries)]
        return {
            "task_id": row.get("task_id", ""),
            "agent_name": row.get("agent_name", ""),
            "task_description": row.get("task_description", ""),
            "session_id": row.get("session_id", ""),
            "status": row.get("status", ""),
            "result": row.get("result", ""),
            "error": row.get("error", ""),
            "logs": logs,
            "summary": self._load(row.get("summary"), {}),
            "created_at": row.get("created_at", ""),
            "updated_at": row.get("updated_at", ""),
        }

    def import_legacy(self) -> int:
        """把旧表 ``sub_agent_logs`` 一次性导入插件表；插件表非空则跳过。"""
        if not self.ensure():
            return 0
        if self._db.query(f"SELECT COUNT(*) AS c FROM {self._table}"):
            return 0
        try:
            ok, rows = legacy_tasks()
        except Exception as e:  # noqa: BLE001 - 旧表不存在是正常态
            logger.debug(f"[SubAgentManager] 旧任务表不可读，跳过导入: {e}")
            return 0
        if not ok or not rows:
            return 0
        imported = 0
        for row in rows:
            task = self._row_to_task(row)
            if not task.get("task_id"):
                continue
            self.save(
                task["task_id"],
                task.get("agent_name", ""),
                task.get("task_description", ""),
                task.get("status", "finished"),
                task.get("result", ""),
                task.get("error", ""),
                task.get("logs", []),
                task.get("summary", {}),
                session_id=task.get("session_id", ""),
            )
            imported += 1
        logger.info(f"[SubAgentManager] 旧任务表导入完成: {imported} 条")
        return imported


def _dispatch_on_manager_thread(method):
    """在主线程启动任务，工具线程只等派发回执。"""

    @wraps(method)
    def submit(self, *args, **kwargs):
        if is_main_thread():
            return method(self, *args, **kwargs)
        try:
            return self._call_on_manager_thread(partial(method, self, *args, **kwargs))
        except TimeoutError as exc:
            logger.warning(str(exc))
            if callback := kwargs.get("on_error"):
                callback(str(exc))
            return False

    return submit


def build_subagent_inbox_delivery(event: Dict[str, Any], *, label: str) -> tuple[Dict[str, Any], str, str]:
    """构造收件箱投递 (envelope, model_text, hook_event) 三元组。

    envelope 给 UI 展示内联引用段（干净正文/任务标签/任务描述/id）；
    model_text 给主智能体模型看（保持原有完整指引格式不变）。
    """
    kwargs = dict(event)
    kind = str(kwargs.get("kind") or "report")
    event_id = str(kwargs["event_id"])
    hook_event = "SubAgentFinished" if kind == "final" else "SubAgentMessage"
    title = {"final": "子代理任务完成", "report": "子代理进展", "question": "子代理提问"}[kind]
    thread_id = str(kwargs.get("thread_id") or "")
    turn_id = str(kwargs.get("turn_id") or "")
    prompt = str(kwargs.get("prompt") or "")
    body = str(kwargs.get("body") or "")
    terminal = str(kwargs.get("terminal") or "")
    text = f"{title} [{label}] {prompt[:160]} (thread_id={thread_id}, turn_id={turn_id})"
    if kind == "question":
        text += f"。请用 subagent_thread(action=send, question_id={event_id}) 回答。"
    if terminal:
        text += f" [{terminal}]"
    envelope = {
        "kind": kind,
        "label": str(label or kwargs.get("agent") or "子代理"),
        "agent": str(kwargs.get("agent") or ""),
        "prompt": prompt,
        "body": body,
        "thread_id": thread_id,
        "turn_id": turn_id,
        "event_id": event_id,
        "terminal": terminal,
        **({"answered": True} if kind == "question" and kwargs.get("answer") else {}),
    }
    text = f"{text}\n{body}"
    return envelope, text, hook_event


def _inject_subagent_result(
    send,
    task_id: str,
    result: str,
    success: bool,
    agent_name: str,
    task_description: str,
    mode: str = "queue",
) -> bool:
    """子代理结果注入（插件所有物）：构建文案并经 session.send 发送。

    由管理器完成链直接调用（send 为 session.send
    裸 callable）。流式中经 mailbox hook 通道静默注入当前对话上下文（worker
    下一轮消费，不打断）；空闲时宿主直接落隐藏 delivery，不启动普通父轮次。
    mode 可选 queue/skip/hook。queue 模式在父会话空闲时会启动一轮新对话。
    """
    if task_id == "__batch_summary__":
        content = str(result or "")
    else:
        status_icon = "✅" if success else "❌"
        agent_label = f"[{agent_name}]" if agent_name else ""
        MAX_RESULT_CHARS = 4096
        if result and len(result) > MAX_RESULT_CHARS:
            result = (
                result[:MAX_RESULT_CHARS] + "\n\n[... 已省略 " + str(len(result) - MAX_RESULT_CHARS) + " 个字符 ...]"
            )
        else:
            result = result or "(无输出)"
        content = (
            f"子代理任务完成: {status_icon} {agent_label} {task_description} (id: {task_id})\n执行结果：\n{result}"
        )
    # task_id 作为幂等投递 ID。它只用于内部收件箱/worker 去重，
    # 不再借用用户消息的 _turn_id，内部 delivery 始终保持独立身份。
    send_kwargs = {"mode": mode, "hook_event": "SubAgentFinished"}
    if task_id != "__batch_summary__":
        send_kwargs["event_id"] = task_id
        send_kwargs["subagent_mail"] = {
            "kind": "final",
            "label": str(agent_name or "子代理"),
            "agent": str(agent_name or ""),
            "prompt": str(task_description or ""),
            "body": str(result),
            "thread_id": "",
            "turn_id": str(task_id),
            "event_id": str(task_id),
        }
    return bool(send(content, **send_kwargs))


def task_presentation(task_id, snapshot, *, status="running", elapsed_seconds=0):
    """稳定的子代理行 DTO；仅使用展示字段，与 UI 控件、执行器和存储无关。

    旧 panel_events 快照字段保留；新前端使用相同投影，并按 task_id 去重。
    thread_id 只用于呈现线程/历史关联，不替代任务身份或授权。
    """
    return {
        "task_id": str(task_id),
        "thread_id": str(snapshot.get("thread") or task_id),
        "session_id": str(snapshot.get("session") or ""),
        "agent_name": str(snapshot.get("agent") or ""),
        "description": str(snapshot.get("description") or ""),
        "model_name": str(snapshot.get("model") or ""),
        "started_at": snapshot.get("started"),
        "phase": str(snapshot.get("phase") or ""),
        "phase_detail": str(snapshot.get("detail") or ""),
        "tool_count": int(snapshot.get("tools") or 0),
        "context": str(snapshot.get("context") or ""),
        "status": str(status or "unknown"),
        "elapsed_seconds": int(elapsed_seconds or 0),
    }


class PanelEvents:
    """按窗口订阅一次。快照和执行器信号在服务端合并，只投递面板需要的字段。"""

    def __init__(self, manager):
        self.manager = proxy(manager)
        self.subscriptions = {}

    def connect(self, notify):
        manager = self.manager
        releases = {}

        def started(tid, agent, description, *, restore=False):
            if tid in releases:
                return
            task = manager.task_snapshot(tid, progress=restore)
            if task is None:
                if restore:
                    return
                task = {"agent": agent, "description": description}
            else:
                release = manager.subscribe_task(
                    tid,
                    tool_call_started=lambda key, name, args: notify("tool", key, None),
                    token_usage_updated=lambda key, pt, ct, total: notify("tokens", key, total),
                    retry_status=lambda key, msg: notify("retry", key, msg),
                    activity_updated=lambda key, phase, detail: notify("activity", key, (phase, detail)),
                )
                if release:
                    releases[tid] = release
            notify("restore" if restore else "start", tid, task)

        def finished(tid, result):
            if release := releases.pop(tid, None):
                release()
            notify("finish", tid, not manager.task_failed(tid))

        def stop():
            while releases:
                releases.popitem()[1]()

        with ExitStack() as cleanup:
            cleanup.callback(stop)
            for signal, callback in ((manager.task_started, started), (manager.task_finished, finished)):
                signal.connect(callback)
                cleanup.callback(signal.disconnect, callback)
            # 先接线，热重载补快照期间启动的任务按 ID 去重。
            for tid in tuple(manager._running_tasks):
                started(tid, "", "", restore=True)
            self.subscriptions.setdefault(notify, []).append(cleanup.pop_all())

    def disconnect(self, notify):
        for cleanup in self.subscriptions.pop(notify, ()):
            cleanup.close()


class SubAgentManager:
    """子智能体管理器 - 管理子智能体任务分发"""

    _dispatch_requested = ServiceEvent()
    task_started = ServiceEvent()  # task_id, agent_name, task_description
    task_finished = ServiceEvent()  # task_id, result
    delivery_status = ServiceEvent()  # task_id, status
    batch_finished = ServiceEvent()  # callback_content, failed（批次全部完成时触发）
    # ★ T24：子智能体 ask 权限请求转发（window_id, task_id, tool_name, arguments）→ 主线程弹窗
    retired = ServiceEvent()  # 父会话连接关闭或插件换代，视图需重新绑定。
    permission_requested = ServiceEvent()

    # [B2-3] 运行中任务硬上限：防御 exec 线程卡死（isFinished 恒 False）
    # 导致 _running_tasks 条目只增不减。超限**拒绝新任务**，而非挤出旧条目——
    # 旧条目挂着真实线程，挤出会丢掉它唯一的取消入口（cancel_all /
    # cancel_task 均按本 dict 定位），反而放大泄漏。正常并发远低于此值。
    # [T36] 200 → 64：与 _finished_tasks 的 maxlen=200 拉开距离。两者相等时，
    # 大量运行中任务拒绝记录会挤掉 _finished_tasks 里真实完成的结果。
    _MAX_RUNNING_TASKS = 64
    # 不同窗口可共享近期落库标记。较旧的任务已从运行集合移除，无需永久保留 ID。
    _archived_frozen = _RecentTaskIds()
    # 失败类终态：引擎空闲时不主动开新轮（流式中仍静默注入上下文）。
    FAILED_TERMINALS = frozenset({"error", "cancelled", "stalled", "interrupted"})

    def __init__(self, agent_manager, tool_resources, get_llm_config: Callable):
        super().__init__()
        self._dispatch_requested.connect(self._run_dispatch, mode="queued")
        self._parent_session = None
        self._agent_manager = agent_manager
        self._tool_resources = tool_resources
        self._get_llm_config = get_llm_config
        self._running_tasks: Dict[str, SubAgentExecutor] = {}
        self.task_finished.connect(self._archive_task)
        self.panel_events = PanelEvents(self)
        # H1：有界字典，防止 _finished_tasks 无限增长（进程生命周期内巨漏）；上限 200，超出弹最旧
        self._finished_tasks = _BoundedTaskDict(
            maxlen=200
        )  # task_id -> {"result": str, "error": str, "session_id": str}
        # task_id → 所属子线程 thread_id：同一子线程的追问/重试/恢复会带新的
        # task_id 但沿用原 thread_id（thread_store.start 以 thread_id or task_id
        # 建轮次）。运行面板按 thread_id 归并行、历史回填按 thread_id 去重。
        self._task_thread_ids = _BoundedTaskDict(maxlen=200)
        # 结算幂等标记：同一 task_id 只进一次完成链。executor 线程的两种出口
        # 信号（finished_with_result / error_occurred）与 stall 路径可能对同一
        # 任务先后到达，重复结算会让 _batch_completed 超发、下一批提前汇总。
        self._settled_tasks = _RecentTaskIds()
        self._task_store: Optional[SubAgentTaskStore] = None
        self.thread_store = None
        self._model_config_for = None
        self._plugin_config_read = None
        self._active_session_id = None
        self._current_session = None
        self._session_storage = None
        self._engine_busy_getter = None
        # 批次计数：本次启动的任务总数
        self._batch_total = 0
        self._batch_completed = 0
        # 批次中尚未交付的任务，包含已提前归档但仍在等完成信号的任务。
        self._batch_task_ids: set = set()
        # 获取主智能体历史消息的回调（由外部设置）
        self._get_history_messages: Optional[Callable[[], List[Dict]]] = None
        # session.send（由宿主机从能力池注入）
        self._session_send: Optional[Callable[..., Any]] = None
        # 当前会话 ID（用于隔离不同会话的子智能体任务）
        self._current_session_id: str = ""
        # 最近一次派发任务所属的会话：交接切到新会话后，无参 subagent_status
        # 在当前会话无任务时回退到此，取回上一任的后台结果。
        self._last_task_session_id: str = ""

        # ========== 日志活力度 Stall 检测 ==========
        self._stall_timeout: int = 300  # 日志静默超时秒数（默认 5 分钟）
        # 单次 API/工具在途硬上限：超过即真死锁，避免豁免变成永久泄漏
        self.IN_FLIGHT_MAX_SECONDS = 1800
        self._stall_timer = MainTimer(self._check_stalled_tasks, 10_000, repeat=True)

    def _default_session_id(self) -> str:
        """当前会话 id：优先 _active_session_id()（窗口当前会话），退回 _current_session_id。"""
        try:
            if self._active_session_id:
                sid = str(self._active_session_id() or "")
                if sid:
                    return sid
        except Exception:  # noqa: BLE001 - 取当前会话失败回退旧字段
            pass
        return str(self._current_session_id or "")

    def _session_workdir(self, session_id: str) -> str:
        """按会话解析工作目录：派发在主线程执行，不能读前台共享 executor 的当前目录。"""
        sid = str(session_id or "")
        if self._parent_session is not None:
            return self._parent_session.get_session_workdir(sid)
        backend = getattr(self._tool_resources, "_backend", None) if self._tool_resources else None
        getter = getattr(backend, "get_session_workdir", None)
        if sid and callable(getter):
            try:
                return str(getter(sid) or "")
            except Exception:  # noqa: BLE001 - 解析失败退回 executor 当前目录
                pass
        if self._tool_resources is not None and hasattr(self._tool_resources, "get_workdir"):
            return str(self._tool_resources.get_workdir() or "")
        return ""

    def set_current_session_id(self, session_id: str):
        """设置当前会话 ID，用于会话隔离"""
        self._current_session_id = session_id

    def set_history_getter(self, getter: Callable[[], List[Dict]]):
        """设置获取主智能体历史消息的回调"""
        self._get_history_messages = getter

    def set_task_store(self, task_store: Optional[SubAgentTaskStore]):
        """注入任务日志存储（插件自有表，未注入则不落库）"""
        self._task_store = task_store

    def _save_task_to_store(
        self,
        task_id: str,
        agent_name: str,
        task_description: str,
        status: str = "running",
        result: str = None,
        error: str = None,
        logs: List[Dict] = None,
        summary: Dict = None,
        session_id: str = "",
    ):
        """保存任务到数据库（插件表），携带会话 ID 以实现会话隔离"""
        if self._task_store is None:
            return False
        try:
            if logs is None or summary is None:
                executor = self._running_tasks.get(task_id)
                if logs is None and executor and hasattr(executor, "get_logs"):
                    logs = executor.get_logs()
                if summary is None and executor and hasattr(executor, "get_summary"):
                    summary = executor.get_summary()
            saved = self._task_store.save(
                task_id,
                agent_name,
                task_description,
                status,
                result,
                error,
                logs or [],
                summary or {},
                session_id=session_id or self._default_session_id(),
                **({"event_logs": True} if self.thread_store is not None else {}),
            )
            return saved is not False
        except Exception as e:
            logger.error(f"[SubAgentManager] 保存任务到数据库失败: {e}")
            return False

    # ========== 日志活力度 Stall 检测 ==========

    def _with_partial_reply_logs(self, task_id: str, logs: List[Dict], status: str) -> List[Dict]:
        """任务异常结束时把已落库的流式片段补入历史卡片日志。"""
        if self.thread_store is None or status in {"running", "paused", "stopping"}:
            return logs
        partial = self.thread_store.partial_reply(task_id)
        if not partial:
            return logs
        result = list(logs or [])
        for field, log_type in (("reasoning_content", "thinking"), ("content", "ai_response")):
            content = _cap_text(partial.get(field, ""), 10000, "内容")
            if content:
                result.append({"type": log_type, "content": content, "_partial": True})
        return result

    def start_stall_detector(self):
        """启动 stall 检测定时器（默认在 SubAgentManager 初始化时未启动，由外部调用）"""
        if not self._stall_timer.active:
            self._stall_timer.start()
            logger.info("[SubAgentManager] Stall 检测器已启动")

    def stop_stall_detector(self):
        """停止 stall 检测定时器"""
        if self._stall_timer.active:
            self._stall_timer.stop()
            logger.info("[SubAgentManager] Stall 检测器已停止")

    def _check_stalled_tasks(self):
        """
        检查所有运行中任务的最后活跃时间，如果日志静默超过 stall_timeout 则 cancel。
        由主循环定时触发（默认每 10 秒）。

        「日志静默」不等于卡死：长思考流式聚合、API 重试退避、长工具执行期间
        都不产日志。executor 暴露在途阶段（get_in_flight_duration），在途且未超
        单次硬上限时豁免；超过硬上限才按真死锁杀，防豁免变成永久线程泄漏。
        """
        import time

        now = time.time()
        for task_id in list(self._running_tasks.keys()):
            executor = self._running_tasks.get(task_id)
            if not executor or not executor.isRunning():
                continue

            last_activity = executor.get_last_activity_time()
            if getattr(executor, "is_paused", False) is True or getattr(executor, "waiting_for_parent", False) is True:
                continue
            if not last_activity:
                continue

            idle_time = now - last_activity
            if idle_time <= self._stall_timeout:
                continue

            # 在途判定：有阻塞 API/工具在跑 → 合法静默，除非已超硬上限
            get_in_flight = getattr(executor, "get_in_flight_duration", None)
            inflight = get_in_flight() if callable(get_in_flight) else None
            if inflight is not None and inflight <= self.IN_FLIGHT_MAX_SECONDS:
                logger.debug(
                    f"[SubAgentManager] Task {task_id[:8]} 静默 {int(idle_time)}s "
                    f"但操作在途 {int(inflight)}s，豁免 stall"
                )
                continue

            if inflight is not None:
                error_msg = (
                    f"Task stalled: in-flight operation exceeded "
                    f"{self.IN_FLIGHT_MAX_SECONDS}s (no log activity for {int(idle_time)}s)"
                )
            else:
                error_msg = f"Task stalled: no log activity for {int(idle_time)}s (timeout={self._stall_timeout}s)"
            logger.warning(
                f"[SubAgentManager] ⚠️ Task {task_id[:8]} ({executor.agent_name}) "
                f"stalled for {int(idle_time)}s, cancelling ({error_msg})"
            )

            # 1. Cancel executor（透传真因，供 worker 终态归档/信号使用）
            try:
                executor.cancel(error_msg)
            except TypeError:  # 兼容旧签名调用方（无 reason 参数）
                executor.cancel()

            # 2. 写入 finished_tasks
            agent_name = executor.agent_name
            task_description = executor.task_description
            logs = executor.get_logs()
            task_session_id = getattr(executor, "_task_session_id", "") or self._default_session_id()
            self._finished_tasks[task_id] = {
                "result": "",
                "error": error_msg,
                "display_name": getattr(executor, "display_name", agent_name),
                "agent_name": agent_name,
                "task_description": task_description,
                "session_id": task_session_id,
                "logs": logs,
            }

            # 3. 保存数据库（status="stalled"）
            self._save_task_to_store(
                task_id,
                agent_name,
                task_description,
                "stalled",
                "",
                error_msg,
                logs,
                session_id=task_session_id,
            )

            if self.thread_store is not None:
                self.thread_store.finish(task_id, "stalled", error_msg)

            # 4. 从 running_tasks 移除（避免 get_finished_tasks 再处理一次）
            #    注意：executor 线程可能还在运行（卡在 API 调用中），
            #    但已经从管理器角度"移除"了，后续 finished_with_result 回调
            #    会因 task_id 不在 running_tasks 而被安全忽略。
            if task_id in self._running_tasks:
                del self._running_tasks[task_id]

            # 5. 统一结算：emit task_finished（UI 归档）+ 批次计数 + 全完成判定。
            #    此前 stall 路径只归档不计数，批次内一个任务 stall 即令批次汇总
            #    永久缺席（执行完/报错都无注入消息的直接成因之一）。线程随后
            #    真正退出再发 error_occurred 时由 _settled_tasks 幂等拦住。
            self._on_executor_finished(task_id, "")

    @staticmethod
    def _connect_cb(signal, callback, connection_type: int | str | None = None):
        """同步等结果的调用方可指定 direct。兼容原有插件使用的数值 1 和 2。"""
        if connection_type in (None, 0, "auto"):
            signal.connect(callback)
        else:
            mode = {1: "direct", 2: "queued"}.get(connection_type, connection_type)
            signal.connect(callback, mode=mode)

    # ========== 完成链（manager 自持：计数/流式注入/全完成判定） ==========

    def _resolve_result_injector(self):
        return _inject_subagent_result

    def _get_session_send(self):
        """返回本连接的 session.send 能力。"""
        if self._session_send is None:
            logger.warning("[SubAgentManager] session.send 不可用，跳过结果注入")
            return None
        return self._session_send

    def set_session_send(self, send: Optional[Callable[..., Any]]) -> None:
        """由服务入口绑定父连接，投递时还需精确指定会话。"""
        self._session_send = send

    def deliver_parent_events(self) -> bool:
        """返回是否仍有本连接待交付的来信。用户手动停止后留待下次输入的信不阻止换代。"""
        store = self.thread_store
        if store is None or self._current_session is None or self._session_storage is None:
            return False
        pending = False
        # [并发会话] 投递驱动覆盖「当前会话 + 收件箱有未确认投递的所有会话」：
        # 只轮询当前会话会让后台会话（无头继续跑）的子代理事件永久滞留收件箱。
        sids: list = []
        cur = None
        try:
            cur = self._current_session()
        except Exception:  # noqa: BLE001 - 拿不到当前会话仍继续后台会话投递
            cur = None
        cur_sid = str(getattr(cur, "session_id", "") or "") if cur is not None else ""
        if cur_sid:
            sids.append(cur_sid)
        try:
            for raw_sid in store.pending_session_ids() or []:
                sid = str(raw_sid or "")
                if sid and sid not in sids:
                    sids.append(sid)
        except Exception as exc:  # noqa: BLE001 - 旧 store 无该方法时退化为只投当前会话
            logger.debug(f"[SubAgentManager] pending_session_ids 不可用: {exc}")
            pending = True
        for sid in sids:
            try:
                if self._parent_session and not self._parent_session.owns(sid):
                    continue
                target = self._parent_session.get_current_session(sid) if self._parent_session else (
                    cur if sid == cur_sid else None
                )
                if self._deliver_session_events(sid, target):
                    pending = True
            except Exception as exc:  # noqa: BLE001 - 单会话投递失败不拦其它会话
                pending = True
                logger.warning(f"[SubAgentManager] 会话 {sid[:8]} 通知投递失败: {exc}")
        return pending

    def _deliver_session_events(self, sid: str, current) -> bool:
        """只确认主会话真实保存的消息，允许目标会话在后台继续。"""
        store = self.thread_store
        if store is None or self._session_storage is None:
            return False
        pending = store.deliveries(sid)
        if not pending:
            return False

        # 入队、出现在内存、真正保存到父会话是三个时刻，只有最后一步可确认。
        from drifox_zero.sdk import normalize_message

        # 父模型可能已经通过查询工具拿到了完整结果。只认这个会话里真实的成功工具回执，
        # 不能把「查到状态」当成「读过结果」，也不能顺带确认汇报或提问。
        finals = {e["turn_id"]: e for e in pending if e["kind"] == "final" and e["terminal"] == "finished"}

        waiting = set()

        def received(messages):
            # 投递号映射到实际的保存凭据。通过查询工具收到完整结果时，只有工具调用号。
            result = {}
            for raw in messages or []:
                if not isinstance(raw, dict):
                    continue
                if finals and raw.get("role") == "tool":
                    for event_id in _queried_finals(raw, finals):
                        result.setdefault(event_id, raw["tool_call_id"])
                    continue
                m = raw
                if (
                    raw.get("role") == "user"
                    and raw.get("_hook_event") in {"SubAgentFinished", "SubAgentMessage"}
                    and raw.get("_hook_injected") is not True
                ):
                    m = normalize_message(raw) or raw
                if m.get("role") == "user" and m.get("_hook_injected") is True and m.get("_delivery_id"):
                    mail = m.get("_subagent_mail")
                    if isinstance(mail, dict) and mail.get("pending"):
                        waiting.add(m["_delivery_id"])
                    else:
                        result[m["_delivery_id"]] = m["_delivery_id"]
            return result

        saved_messages = (self._session_storage().get(sid) or {}).get("messages") or []
        saved = received(saved_messages)
        live = received(current.messages) if current is not None else {}
        persist = getattr(self._parent_session, "persist_mail_receipt", None)
        deferred_mail = getattr(self._parent_session, "deferred_mail", None)
        deferred = deferred_mail(sid) if callable(deferred_mail) else set()
        # 会话最后一次活动时间：事件早于它说明用户在该任务结束后又继续说过话，
        # 打开这类历史会话只标记已读，不补发。
        activity_ts = self._last_activity_ts(saved_messages)
        if current is not None:
            live_ts = self._last_activity_ts(current.messages)
            if live_ts is not None and (activity_ts is None or live_ts > activity_ts):
                activity_ts = live_ts
        acknowledge = set()
        hold = set()
        batch = []
        size = 0
        for event in pending:
            key = event["event_id"]
            if key in saved:
                acknowledge.add(key)
                continue
            if key in live:
                if getattr(current, "is_temp", False) is True:
                    acknowledge.add(key)
                else:
                    hold.add(key)
                    # 繁忙时由工作线程保存。空闲时若仍只有内存记录，补存一次整个会话，
                    # 后续心跳以实际读回的投递号确认。查询工具读到的最终结果不重复发送。
                    if callable(persist) and not self._engine_busy(sid):
                        persist(sid, live[key])
                        persist = None
                continue
            if key in deferred:
                # 用户停止或策略限额留下的信仍有效，等下次真实请求读取，避免反复抢租约。
                hold.add(key)
                continue
            if key in waiting:
                # 预写占位不是 worker 的阅读回执。忙时继续等，空闲时可立即重新调度。
                if self._engine_busy(sid):
                    hold.add(key)
                    continue
            elif self._suppress_delivery(event, activity_ts, sid):
                # 历史/失败终态不作为新消息补发：开新轮会打断用户且浪费模型调用。
                # 结果仍可在子代理面板与会话卡查看，收件箱只需标记已读。
                logger.debug(
                    f"[SubAgentManager] 跳过终态补投 {key} terminal={event.get('terminal')} "
                    f"created_ts={event.get('created_ts')} activity_ts={activity_ts}"
                )
                acknowledge.add(key)
                continue
            # 同一父会话的一批来信只唤醒一次。限制单次主循环工作量，超长单封仍完整投递。
            envelope, text, hook_event = build_subagent_inbox_delivery(event, label=self._preset_label(event["agent"]))
            if batch and size + len(text) > 65536:
                break
            batch.append(dict(text=text, event_id=key, hook_event=hook_event, subagent_mail=envelope))
            size += len(text)
            if len(batch) >= 16:
                break

        keys = [item["event_id"] for item in batch]
        if hasattr(store, "update_deliveries"):
            selected = acknowledge | hold | set(keys)
            changed = store.update_deliveries(
                [row for row in pending if row["event_id"] in selected],
                acknowledge=acknowledge, hold=hold, retry=waiting - hold,
            )
        else:
            # 热重载期间旧服务仍可能持有单条投递接口。
            for key in acknowledge:
                store.acknowledge(key)
            for key in hold:
                store.hold_live(key)
            for key in waiting.intersection(keys):
                store.release(key)
            changed = {key for key in keys if store.claim(key)}
        batch = [item for item in batch if item["event_id"] in changed]
        if batch:
            send = self._get_session_send()
            accepted = False
            if send:
                try:
                    first, *rest = batch
                    accepted = bool(send(
                        first["text"], expected_session_id=sid, event_id=first["event_id"],
                        hook_event=first["hook_event"], subagent_mail=first["subagent_mail"],
                        **({"subagent_batch": rest} if rest else {}),
                    ))
                except Exception as exc:  # noqa: BLE001 - 通知留在收件箱重试
                    logger.warning(f"[SubAgentManager] 父会话通知入队失败，保留待重试 {sid}: {exc}")
            if hasattr(store, "settle_delivery_leases"):
                store.settle_delivery_leases([item["event_id"] for item in batch], accepted=accepted)
            else:
                settle = store.extend_lease if accepted else store.release
                for item in batch:
                    settle(item["event_id"])
        # 本轮刚确认的记录下一轮自然消失。只要还在投递或等保存，就保留当前服务实例。
        return any(event["event_id"] not in deferred for event in pending)

    def _suppress_delivery(self, event: Dict[str, Any], activity_ts: Optional[float], session_id: str = "") -> bool:
        """终态事件补投门槛（只在收件箱通道生效）。

        - 失败类（error/cancelled/stalled/interrupted）在引擎空闲时不主动
          发消息开新轮；结果留在子代理面板与会话卡。流式中仍按 hook 静默
          注入当前轮，不丢信息。
        - 历史轮次：引擎空闲且事件创建时间早于用户最后一条发言，说明用户
          在该任务结束后又继续说过话，打开历史会话只标记已读不补发。
        - 旧库事件没有 created_at：一律按历史处理。

        非终态（report/question）不设门槛：进展与提问需要实时送达。
        """
        terminal = str(event.get("terminal") or "")
        if not terminal:
            return False
        created_ts = event.get("created_ts")
        if created_ts is None:
            return True
        if self._engine_busy(session_id):
            return False
        if terminal in self.FAILED_TERMINALS:
            return True
        return activity_ts is not None and created_ts < activity_ts

    @staticmethod
    def _message_ts(message: Any) -> Optional[float]:
        """消息时间戳（epoch 秒）。历史消息是本地时间字符串，新消息可能带 ts_ms。"""
        if not isinstance(message, dict):
            return None
        ts = message.get("ts_ms")
        if isinstance(ts, (int, float)) and ts > 0:
            return float(ts) / 1000.0
        ts = message.get("timestamp")
        if isinstance(ts, (int, float)) and ts > 0:
            return float(ts)
        if isinstance(ts, str) and ts:
            try:
                from datetime import datetime

                return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").timestamp()
            except ValueError:
                return None
        return None

    @classmethod
    def _last_activity_ts(cls, messages: Any) -> Optional[float]:
        # 只有用户继续发言才表示已进入别的话题。模型回答、内部汇报和工具结果
        # 都可能恰好在子任务结束和收件箱下一次轮询之间落盘。
        for message in reversed(list(messages or [])):
            if not isinstance(message, dict) or message.get("role") != "user":
                continue
            if message.get("_hook_injected") or message.get("_hook_event") or message.get("_delivery_id"):
                continue
            ts = cls._message_ts(message)
            if ts is not None:
                return ts
        return None

    def _engine_busy(self, session_id: str = "") -> bool:
        """目标会话引擎是否正在流式（未注入回调时保守按繁忙处理，维持原补投行为）。"""
        getter = self._engine_busy_getter
        if not callable(getter):
            return True
        try:
            try:
                return bool(getter(session_id))
            except TypeError:
                return bool(getter())
        except Exception:  # noqa: BLE001 - 状态读取失败时不吞通知
            return True

    def _dispatch_result_injection(
        self, task_id: str, result: str, success: bool, agent_name: str, task_description: str, session_id: str = ""
    ) -> bool:
        """单条结果经插件注入器发送。

        mode=queue：空闲父会话启动新轮，流式父会话由 mailbox 保持当前轮注入。
        宿主 backend 负责可靠追加隐藏 delivery 并按 delivery_id 去重。
        文案构建与通道选择均为插件所有物。
        """
        injector = self._resolve_result_injector()
        send = self._get_session_send()
        if injector is None or send is None:
            return False
        # 结果注入也使用可靠投递 ID。能力层只有在携带目标 session_id 时
        # 才允许 event_id 投递，避免子代理结果被当成普通用户轮次。
        # [统一会话] 目标会话取任务锁定的 session_id（并发对话下任务完成时窗口可能已切到
        # 其它会话，读窗口当前会话会把结果投错会话）；拿不到才回退当前会话。
        target_session_id = str(session_id or "").strip()
        if not target_session_id:
            current = None
            try:
                current = self._current_session() if callable(self._current_session) else None
            except Exception:
                current = None
            target_session_id = str(getattr(current, "session_id", "") or "")

        def send_result(text, **kwargs):
            if kwargs.get("event_id") and target_session_id:
                kwargs.setdefault("expected_session_id", target_session_id)
            return send(text, **kwargs)

        try:
            delivered = injector(send_result, task_id, result, success, agent_name, task_description, mode="queue")
        except Exception as e:  # noqa: BLE001 - 插件异常不拖垮完成链
            logger.warning(f"[SubAgentManager] 注入器异常: {e}")
            return False
        logger.debug(f"[SubAgentManager] 结果注入: task_id={task_id[:12]}, delivered={delivered}")
        return bool(delivered)

    def _on_executor_error(self, task_id: str, error: str):
        """executor error 出口统一结算。

        run() 的 error_occurred（执行异常 / 被 cancel / agent 丢失）此前无人
        监听（subagent_para 传 on_error=None），_batch_completed 永久缺口 →
        批次汇总与单条注入永不触发，面板行也收不了尾。全部转入完成链：
        归档 + 批次计数 + 全完成判定。若线程之后又发 finished_with_result，
        由 _settled_tasks 拦住。
        """
        ex = self._running_tasks.get(task_id)
        if ex is not None and not getattr(ex, "_execution_error", None):
            ex._execution_error = error or "SubAgent execution error"
        self._on_executor_finished(task_id, "")

    def _on_executor_finished(self, task_id: str, result: str):
        """executor 完成回调（manager 内部接线，AutoConnection 落主线程）。

        职责：广播完成（面板收尾 + 归档）→ 单任务注入 → 批次计数复位。
        批次汇总（「子智能体全部完成。共 N 个…」）已于 2026-11-13 停发：
        每条结果在完成时逐条注入，末尾汇总只是重复通知。

        ``task_finished`` 必须在正常完成路径发射：面板行靠它打完成标记、
        窗口宿主靠它把任务归档进 _finished_tasks/插件表。此前只有 stalled /
        cancel 路径发射，行会永远停在「执行中」且计时器无限累加。
        """
        # 结算幂等：同一 task_id 只进一次完成链（error 与 finished 信号可能
        # 先后到达；stall 路径与线程退出信号亦然）。超发会令批次提前汇总。
        executor = self._running_tasks.get(task_id)
        if task_id in self._settled_tasks:
            return
        # 老回调可能在近期去重标记及归档都被淘汰后才到达。不得把它计入下一批。
        if executor is None and task_id not in self._batch_task_ids and task_id not in self._finished_tasks:
            return
        self._settled_tasks.add(task_id)
        self._batch_task_ids.discard(task_id)
        # 失败判定以 error 为唯一真值源：executor 还在就读它的 _execution_error，
        # 已从 running_tasks 移除（stall / 宿主提前归档）则回退 _finished_tasks
        # 归档的 error。此前只用 executor 判定，stall 路径先删 running_tasks
        # 再进完成链，executor 为 None → 一律 success=True，失败任务被注入成 ✅。
        archived = self._finished_tasks.get(task_id) or {}
        error_text = str(getattr(executor, "_execution_error", "") or "") or str(archived.get("error") or "")
        success = not error_text
        agent_name = (getattr(executor, "agent_name", "") if executor else "") or archived.get("agent_name", "")
        task_description = (getattr(executor, "task_description", "") if executor else "") or archived.get(
            "task_description", ""
        )
        # 失败任务没有 result，正文用错误原因：否则注入出去的是「(无输出)」，
        # 主智能体只看到 ❌ 却不知道死在哪，等于把失败信息又吞了一层。
        inject_body = result if success else (error_text or result)

        try:
            self.task_finished.emit(task_id, result)
        except Exception as e:  # noqa: BLE001 - 广播失败不阻断注入/批次汇总
            logger.error(f"[SubAgentManager] task_finished.emit 失败 (finished path): {e}")

        # 逐条交付：任务一完成就注入，不等同批其他任务。流式中经 hook 静默进
        # 当前轮上下文，空闲时直接写入 mailbox，交付延迟不再由最慢任务
        # 决定（此前空闲态整批攒到末尾，一个 stall 就扣住全部已完成结果）。
        # 单条注入与批次汇总由此解耦，streaming 只决定汇总走哪条通道。
        source_session = str(getattr(executor, "_task_session_id", "") or archived.get("session_id") or "")
        # [统一会话] 不再要求「任务属当前激活会话」：并发会话下后台会话的子代理结果
        # 也必须投回它自己的会话（expected_session_id 路由），不能丢失。
        if not self.thread_store or not source_session:
            label = getattr(executor, "display_name", "") or archived.get("display_name") or agent_name
            delivered = self._dispatch_result_injection(
                task_id, inject_body, success, label, task_description, session_id=source_session
            )
            self.delivery_status.emit(task_id, "已自动投递" if delivered else "等待投递")
        else:
            self.delivery_status.emit(task_id, "已进入投递队列")

        # 批次计数与全完成判定
        self._batch_completed += 1
        if self._batch_total <= 0 or self._batch_completed < self._batch_total:
            return

        # 🗑️ 批次汇总消息停发（2026-11-13 用户要求「全部执行完成的消息不需要发了」）：
        # 每条结果已在完成时逐条注入，末尾再来一条「子智能体全部完成。共 N 个…」
        # 只是重复通知，多任务批次还要为它多开一轮对话。计数仍需复位，供下一批
        # 重新记账（_batch_total/_batch_completed/_batch_task_ids 三件套）。
        self._batch_total = 0
        self._batch_completed = 0
        self._batch_task_ids = set()

    def _call_on_manager_thread(self, launch):
        receipt = Future()
        self._dispatch_requested.emit(receipt, launch)
        try:
            return receipt.result(timeout=10)
        except TimeoutError:
            if receipt.cancel():
                raise TimeoutError("窗口未能及时处理子任务派发，请重试") from None
            return receipt.result()  # 已开始执行，必须取实际回执，避免重复提交。

    def _run_dispatch(self, receipt, launch):
        if receipt.set_running_or_notify_cancel():
            try:
                receipt.set_result(launch())
            except Exception as exc:
                receipt.set_exception(exc)

    def _preset_label(self, agent_id):
        lookup = getattr(self._agent_manager, "get_agent", None)
        preset = lookup(agent_id) if agent_id and callable(lookup) else None
        return getattr(preset, "display_name", "") or agent_id

    def list_profiles(self):
        return [
            {
                "id": a.name,
                "display_name": a.display_name or a.name,
                "description": a.description,
                "model": a.model or "",
                "model_tier": getattr(a, "model_tier", ""),
                "executor": a.executor_kind(),
            }
            for a in self._agent_manager.list_subagents()
        ]

    def list_model_profiles(self) -> Dict[str, Any]:
        """可用的模型分级档案（只含 id/名称/场景，不含具体模型）。

        分级关闭时返回 ``enabled=False``：派发一律走统一模型，
        档案 ID 传了也不生效，工具侧据此不暴露选项。
        """
        read = self._plugin_config_read
        if read is None:
            return {"enabled": False, "profiles": []}
        try:
            enabled = bool(read("tiered_models", False))
        except Exception as exc:  # noqa: BLE001 - 读不到按关闭处理
            logger.warning(f"[SubAgentManager] 分级开关读取失败: {exc}")
            enabled = False
        if not enabled:
            return {"enabled": False, "profiles": []}
        return {
            "enabled": True,
            "profiles": [
                {"id": p["id"], "label": p["label"], "description": p["description"]} for p in self._profile_catalog()
            ],
        }

    def _model_query(self, agent, model: str, model_tier: str) -> str:
        """返回本轮指定的模型查询；空值交给统一模型及当前会话的回退链。"""
        return self._model_query_with_profile(agent, model, model_tier, "")

    def _profile_catalog(self) -> List[Dict[str, str]]:
        read = self._plugin_config_read
        legacy = {}
        raw = None
        if read is not None:
            try:
                raw = read("model_profiles", "")
                legacy = {tier: read(f"model_{tier}", "") for tier in MODEL_TIERS}
            except Exception as exc:
                logger.warning(f"[SubAgentManager] 模型档案读取失败: {exc}")
        return normalize_model_profiles(raw, legacy)

    def _model_query_with_profile(self, agent, model: str, model_tier: str, model_profile: str) -> str:
        """返回本轮指定的模型查询；档案 ID 同时兼容旧 model_tier。"""
        requested = str(model_profile or model_tier or "").strip().lower()
        read = self._plugin_config_read
        if read is not None:
            if not read("tiered_models", False):
                return ""
            profile_id = requested or (
                ""
                if model
                else str(getattr(agent, "model_profile", "") or getattr(agent, "model_tier", "") or "").strip().lower()
            )
            if profile_id:
                profiles = {item["id"]: item for item in self._profile_catalog()}
                profile = profiles.get(profile_id)
                if profile is None:
                    raise ValueError(f"未知模型档案 {profile_id}")
                return str(profile.get("model") or "").strip()
        return model or getattr(agent, "model", "") or ""

    @_dispatch_on_manager_thread
    def execute_task(
        self,
        task_id: str,
        agent_name: str,
        task_description: str,
        parent_context: str = "",
        on_finished: Callable[[str], None] = None,
        on_error: Callable[[str], None] = None,
        on_progress: Callable[[str], None] = None,
        executor_ref: Dict = None,
        share_context: bool = False,  # 是否共享主智能体上下文
        session_id: str = "",  # 所属会话 ID（任务创建时锁定，避免跨会话覆盖）
        llm_config: Dict = None,  # 可选：预解析的 LLM 配置（支持覆盖模型）
        connection_type: int | str | None = None,  # 回调连接方式；None=沿用默认 AutoConnection
        thread_id: str = "",
        parent_thread_id: str = "",
        source_turn: str = "",
        thread_history: Optional[List[Dict]] = None,
        model: str = "",
        model_tier: str = "",
        model_profile: str = "",
    ) -> bool:
        """执行子智能体任务

        Args:
            session_id: 所属会话 ID。任务创建时即锁定该值，
                        后续回调不再读取全局 _current_session_id，
                        避免同一窗口内切换会话后异步回调用错 session_id。
            llm_config: 预解析的 LLM 配置（可选）。传入时跳过内部 _get_llm_config() 调用，
                        用于 --model=xxx 覆盖模型/服务商的场景。
            connection_type: 等待结果的线程传 direct，在执行线程内通知等待者，避免阻塞主循环。
        """
        # 在任务创建时即锁定 session_id，不依赖后续的全局状态
        task_session_id = session_id or self._default_session_id()
        parent = self._parent_session
        if parent and (not task_session_id or not parent.owns(task_session_id)):
            if on_error:
                on_error("父会话不可用")
            return False

        # 验证 agent 是否存在且是有效的子智能体类型
        agent = self._agent_manager.get_agent(agent_name)
        if not agent:
            error_msg = f"Agent not found: {agent_name}"
            logger.error(f"[SubAgentManager] {error_msg}")
            # 立即触发完成信号，让任务不卡在 running 状态
            self._finished_tasks[task_id] = {
                "result": "",
                "error": error_msg,
                "agent_name": agent_name,
                "session_id": task_session_id,
            }
            if on_error:
                on_error(error_msg)
            return False

        # 只允许 mode 为 subagent 或 all 的 agent 作为子智能体
        if not agent.is_subagent():
            error_msg = f"Agent '{agent_name}' cannot be used as subagent (mode: {agent.mode})"
            logger.error(f"[SubAgentManager] {error_msg}")
            self._finished_tasks[task_id] = {
                "result": "",
                "error": error_msg,
                "agent_name": agent_name,
                "session_id": task_session_id,
            }
            if on_error:
                on_error(error_msg)
            return False

        try:
            # [B2-3] 运行中任务硬上限：超限拒绝新任务并告警。
            # 拒绝而非挤出旧条目——旧条目挂着真实线程，挤出会丢失唯一取消入口。
            if len(self._running_tasks) >= self._MAX_RUNNING_TASKS:
                error_msg = (
                    f"Too many running subagent tasks: {len(self._running_tasks)}"
                    f" >= {self._MAX_RUNNING_TASKS}, task {task_id} rejected"
                )
                logger.warning(f"[SubAgentManager] {error_msg}")
                self._finished_tasks[task_id] = {
                    "result": "",
                    "error": error_msg,
                    "agent_name": agent_name,
                    "session_id": task_session_id,
                }
                if on_error:
                    on_error(error_msg)
                return False

            model_ref = ""
            spec = getattr(agent, "executor", None)
            kind = str(spec.get("kind") or "").strip().lower() if isinstance(spec, dict) else ""
            external = kind not in ("", "builtin")
            if external:
                # 外部进程自行管理凭据，工厂只收到模型选择。
                llm_config = {"model": model or (llm_config or {}).get("model") or getattr(agent, "model", "") or ""}
            elif not isinstance(llm_config, dict):
                selected = self._model_query_with_profile(agent, model, model_tier, model_profile)
                if selected and selected != "inherit":
                    model_ref = selected
                    llm_config = self._model_config_for(selected) if self._model_config_for else None
                    if not llm_config:
                        raise ValueError(f"找不到模型配置 {selected}")
                else:
                    llm_config = self._get_llm_config(task_session_id) if parent else self._get_llm_config()
            else:
                model_ref = model  # 续聊由调用方传入已经确认的完整模型引用
            if not llm_config:
                raise ValueError("No LLM config available")
            resolved_name = str(llm_config.get("模型名称") or llm_config.get("model") or "")
            if not external and (provider := llm_config.get("config_id") or llm_config.get("display_name")):
                model_ref = f"{provider}:{resolved_name}"
            elif not model_ref or ":" not in model_ref:
                model_ref = resolved_name

            # 如果启用共享上下文，将获取完整的上下文信息
            full_context = parent_context
            history = partial(parent.history, task_session_id) if parent else self._get_history_messages
            if share_context and history:
                try:
                    history_messages = history() or []
                    if history_messages:
                        # 格式化历史消息
                        history_lines = []
                        max_chars = 1000  # 完整上下文字符限制
                        for msg in history_messages:
                            role = msg.get("role", "user")
                            content = msg.get("content", "")
                            if isinstance(content, list):
                                content = "".join(c.get("text", "") for c in content if isinstance(c, dict))
                            if content:
                                truncated = content[:max_chars] + ("..." if len(content) > max_chars else "")
                                history_lines.append(f"**{role}**: {truncated}")

                        if history_lines:
                            history_section = "\n\n## 主智能体完整上下文\n" + "\n".join(history_lines)
                            if parent_context:
                                full_context = f"{parent_context}{history_section}"
                            else:
                                full_context = history_section.lstrip("\n\n")
                except Exception as e:
                    logger.warning(f"[SubAgentManager] 获取上下文失败: {e}")

            # 轮数上限：agent.steps 显式声明优先（None=激活策略兜底，默认 subagent 策略 30）
            max_iterations = agent.steps

            spawn = create_executor
            if parent:
                spawn = partial(parent.spawn, spawn)
            executor = spawn(
                SubAgentExecutor,
                getattr(agent, "executor", None),
                task_id=task_id,
                agent_name=agent_name,
                task_description=task_description,
                model_profile=str(
                    model_profile
                    or model_tier
                    or getattr(agent, "model_profile", "")
                    or getattr(agent, "model_tier", "")
                    or ""
                ),
                llm_config=llm_config,
                agent_manager=self._agent_manager,
                tool_resources=self._tool_resources,
                parent_context=full_context,
                is_subagent_call=True,  # 标记为被主智能体调用
                max_iterations=max_iterations,  # 传递最大迭代次数限制
            )
            # 在 executor 上存储 session_id，供后续回调使用
            executor._task_session_id = task_session_id
            executor.display_name = getattr(agent, "display_name", "") or agent_name

            # 设置日志存储回调（用 lambda 默认参数在定义时锁定 session_id，避免闭包 late-binding）
            if self._task_store is not None:
                executor.set_log_store_callback(
                    lambda *args, _sid=task_session_id: self._save_task_to_store(*args, session_id=_sid)
                )

            # 【新增】设置历史消息获取回调
            if history:
                executor.set_history_getter(history)

            if executor_ref is not None:
                executor_ref["executor"] = executor

            if on_finished:
                self._connect_cb(executor.finished_with_result, on_finished, connection_type)
            if on_error:
                self._connect_cb(executor.error_occurred, on_error, connection_type)
            if on_progress:
                self._connect_cb(executor.progress_updated, on_progress, connection_type)

            # 完成链内部接线：manager 自持完成处理（批次计数/流式注入/全完成判定），
            # 不再绕道 main_widget 转发。恒 AutoConnection（回调落主线程，
            # 不跟随调用方 connection_type——同步等待型调用方的 DirectConnection
            # 会让本回调在 executor 线程执行，与主线程 UI 归档槽产生时序竞争）。
            executor.finished_with_result.connect(self._on_executor_finished)
            # error 出口同样进完成链：此前 error_occurred 无人监听（on_error
            # 为 None 的 subagent_para 路径），批次计数永久缺口 → 批次汇总/
            # 单条注入永不触发，模型永远等不到 [后台任务状态] 通知。
            executor.error_occurred.connect(self._on_executor_error)

            # ★ T24：转发子智能体 ask 权限请求到主线程（带 window_id 供多窗口定位弹窗）
            executor.permission_requested.connect(self._forward_permission_request)

            self._task_thread_ids[task_id] = thread_id or task_id

            if self.thread_store is not None:
                cwd = self._session_workdir(task_session_id)
                self.thread_store.start(
                    task_id,
                    thread_id or task_id,
                    task_session_id,
                    parent_thread_id or task_session_id,
                    source_turn,
                    agent_name,
                    task_description,
                    str(cwd or ""),
                    model_ref,
                )
                executor.thread_store = self.thread_store
                executor.thread_history = thread_history
                executor.thread_cwd = str(cwd or "")
            self._running_tasks[task_id] = executor

            # 记录最近派发任务所属会话，供交接后 subagent_status 回退查询
            if task_session_id:
                self._last_task_session_id = task_session_id

            # 批次计数：本次启动的任务数
            self._batch_total += 1
            self._batch_task_ids.add(task_id)

            # 保存到数据库（传入锁定的 task_session_id）
            self._save_task_to_store(task_id, agent_name, task_description, "running", session_id=task_session_id)

            try:
                executor.start()
            except Exception as exc:
                self._save_task_to_store(
                    task_id, agent_name, task_description, "error", error=str(exc), session_id=task_session_id
                )
                self._running_tasks.pop(task_id, None)
                self._batch_task_ids.discard(task_id)
                self._batch_total -= 1
                if self.thread_store is not None:
                    self.thread_store.finish(task_id, "error", "执行线程启动失败")
                raise

            try:
                self.task_started.emit(task_id, agent_name, task_description)
            except Exception as e:
                logger.error(f"[SubAgentManager] task_started.emit failed: {e}", exc_info=True)

            logger.info(f"[SubAgentManager] Started task {task_id} with agent {agent_name}")
            return True

        except Exception as e:
            self._finished_tasks[task_id] = {"error": str(e), "agent_name": agent_name, "session_id": task_session_id}
            logger.error(f"[SubAgentManager] Failed to execute task: {e}")
            if on_error:
                on_error(str(e))
            return False

    def _forward_permission_request(self, task_id: str, tool_name: str, arguments: dict):
        """转发 executor 的权限请求到主线程（SubAgentManager → main_widget）。

        携带 window_id（来自 executor 所在窗口的 backend），供多窗口场景
        精确定位弹窗归属。
        """
        executor = self._running_tasks.get(task_id)
        if not self.permission_requested.has_listeners():
            self.respond_permission(task_id, False)
            return
        window_id = self._parent_session.scope_id if self._parent_session else ""
        if not window_id and executor is not None and executor.tool_resources is not None:
            backend = getattr(executor.tool_resources, "_backend", None)
            if backend is not None:
                window_id = getattr(backend, "_window_id", "") or ""
        self.permission_requested.emit(window_id, task_id, tool_name, arguments)

    def respond_permission(self, task_id: str, allow: bool):
        """主线程响应用户决策 → 转交 executor（ask 分支继续/拒绝）。"""
        executor = self._running_tasks.get(task_id)
        if executor is not None:
            executor.respond_permission(allow)
        else:
            logger.warning(f"[SubAgentManager] respond_permission: task {task_id} 不存在")

    def stop_task(self, task_id):
        """面板中止与自然完成走相同的幂等交付路径。"""
        executor = self._running_tasks.get(task_id)
        if executor is None or task_id in self._settled_tasks:
            return None
        info = self.task_snapshot(task_id)
        reason = "用户已手动中止子代理"
        executor._execution_error = reason
        try:
            executor.cancel(reason)
        except TypeError:
            executor.cancel()
        if self._running_tasks.get(task_id) is executor:
            self._on_executor_finished(task_id, "")
        return info

    def task_failed(self, task_id):
        archive = self._finished_tasks.get(task_id) or {}
        return bool(archive.get("error") or getattr(self._running_tasks.get(task_id), "_execution_error", None))

    def task_snapshot(self, task_id, *, progress=False):
        executor = self._running_tasks.get(task_id)
        if executor is None:
            return None
        config = getattr(executor, "llm_config", None) or {}
        summary = {}
        if progress and callable(getattr(executor, "get_summary", None)):
            try:
                summary = executor.get_summary() or {}
            except Exception as exc:
                logger.debug(f"恢复子代理摘要失败 {task_id}: {exc}")
        data = {
            "agent": getattr(executor, "display_name", "") or getattr(executor, "agent_name", ""),
            "description": getattr(executor, "task_description", ""),
            "model": str(config.get("模型名称") or config.get("model") or ""),
            "session": getattr(executor, "_task_session_id", ""),
            "thread": self._task_thread_ids.get(task_id) or task_id,
            "started": getattr(executor, "start_time", None),
            "phase": getattr(executor, "_activity_phase", ""),
            "detail": getattr(executor, "_activity_detail", ""),
            "tools": int(summary.get("tool_call_count") or 0),
            "context": str(summary.get("context_usage") or ""),
        }
        data["presentation"] = task_presentation(
            task_id, data, elapsed_seconds=summary.get("elapsed_seconds") or 0,
        )
        return data

    def presentation(self, action, session_id, task_id=""):
        """仅供持有当前 runtime 作用域的前端使用，永不以活跃窗口回退。

        snapshot 返回当前任务及有限条已归档记录，logs/stop 均核验具体任务归属。
        视图关闭只解除现有 panel_events 订阅；这里不拥有执行器生命周期。
        """
        parent = self._parent_session
        if not isinstance(session_id, str) or not session_id or parent is None or not parent.owns(session_id):
            raise PermissionError("会话不属于该子代理运行时")
        if action == "snapshot":
            if task_id:
                raise ValueError("snapshot 不接受任务 ID")
            self._sync_finished()
            rows = {}
            for tid, executor in tuple(self._running_tasks.items()):
                if getattr(executor, "_task_session_id", "") != session_id:
                    continue
                if snapshot := self.task_snapshot(tid, progress=True):
                    if snapshot["session"] == session_id:
                        rows[tid] = snapshot["presentation"]
            if self._task_store is not None:
                for row in self._task_store.presentation_rows(session_id, self.thread_store):
                    tid = row["task_id"]
                    if tid not in rows:
                        rows[tid] = task_presentation(tid, {
                            "session": row["session_id"], "thread": row["thread_id"],
                            "agent": row["agent_name"], "description": row["task_description"],
                        }, status=row["status"])
            for tid, row in reversed(tuple(self._finished_tasks.items())):
                if tid in rows or len(rows) >= self._MAX_RUNNING_TASKS + 64 or row.get("session_id") != session_id:
                    continue
                rows[tid] = task_presentation(tid, {
                    "session": session_id, "thread": self._task_thread_ids.get(tid),
                    "agent": row.get("display_name") or row.get("agent_name"),
                    "description": row.get("task_description"),
                    "tools": row.get("tool_call_count"),
                }, status="error" if row.get("error") else "finished", elapsed_seconds=row.get("elapsed_seconds"))
            return {"session_id": session_id, "tasks": list(rows.values())}

        if action not in ("logs", "stop") or not isinstance(task_id, str) or not task_id:
            raise ValueError("未知子代理呈现操作或缺少任务 ID")
        executor = self._running_tasks.get(task_id)
        if executor is not None and getattr(executor, "_task_session_id", "") != session_id:
            raise PermissionError("任务不属于该会话")
        if action == "stop":
            # 只取消此会话内仍在运行的确切任务；不能借 thread_id 或旧会话操控。
            if executor is None:
                return {"accepted": False}
            stopped = self.stop_task(task_id)
            return {"accepted": stopped is not None, "task": stopped["presentation"] if stopped else None}

        # 先限制数据库查询的归属，再加载日志；不要调用不带作用域的 get_task_logs。
        if self._task_store is not None:
            self._sync_finished()
            if row := self._task_store.get_for_session(session_id, task_id):
                return self._stored_task(task_id, row)
        row = self._finished_tasks.get(task_id)
        if executor is not None or row is not None and row.get("session_id") == session_id:
            data = self._memory_task(task_id, with_log=True)
            if data.get("session_id") == session_id:
                return data
        return {"found": False, "status": "unknown", "summary": {}, "logs": []}

    def running_snapshot(self):
        return {key: info for key in list(self._running_tasks) if (info := self.task_snapshot(key))}

    def subscribe_task(self, task_id, **callbacks):
        executor = self._running_tasks.get(task_id)
        if executor is None:
            return None
        connections = []
        for name in ("tool_call_started", "token_usage_updated", "retry_status", "activity_updated"):
            signal = getattr(executor, name, None)
            if signal is not None and name in callbacks:
                signal.connect(callbacks[name])
                connections.append((name, callbacks[name]))

        def release():
            while connections:
                name, fn = connections.pop()
                try:
                    getattr(executor, name).disconnect(fn)
                except (RuntimeError, TypeError, AttributeError):
                    pass

        return release

    def cancel_task(self, task_id: str) -> bool:
        """取消子智能体任务"""
        if task_id in self._running_tasks:
            self._running_tasks[task_id].cancel()
            return True
        return False

    def inherited_turn(self, session_id, thread_id="", turn_id=""):
        # 只认分支实际复制的派发记录；用户粘贴的 ID、工具查询结果均不能授权。
        if self._current_session is None or self._session_storage is None:
            return None
        current = self._current_session()
        if current is None or current.session_id != session_id:
            return None
        if not thread_id and turn_id:
            thread_id = self.thread_store.thread_for_turn(turn_id)
        if not thread_id:
            return None
        visible = _dispatch_receipts(current.messages, thread_id, turn_id)
        if not visible:
            return None
        source_turn = next(reversed(visible))
        owner = self.thread_store.owner_session(thread_id, source_turn)
        if not owner or owner == session_id:
            return None
        source = self._session_storage().get(owner)
        original = _dispatch_receipts((source or {}).get("messages") or [], thread_id, source_turn)
        if original.get(source_turn) != visible[source_turn]:
            return None
        return self.thread_store.lookup(owner, thread_id, source_turn)

    def wait_threads(self, session_id, thread_ids, *, after=0, timeout=10, turn_id=""):
        if (
            not isinstance(thread_ids, list)
            or not 1 <= len(thread_ids) <= 64
            or not all(isinstance(t, str) and t for t in thread_ids)
        ):
            raise ValueError("请提供 1 至 64 个子线程 ID")
        rows = [self.control_thread(session_id, "status", tid, turn_id=turn_id) for tid in dict.fromkeys(thread_ids)]
        seconds = 0 if is_main_thread() else min(10, max(0, timeout))
        deadline = time.monotonic() + seconds
        store = self.thread_store
        while True:
            revision = store.revision
            rows = [store.lookup(r["session_id"], r["thread_id"], r["turn_id"]) for r in rows]
            events = store.notifications([r["turn_id"] for r in rows], after)
            remaining = deadline - time.monotonic()
            if events or remaining <= 0 or all(r["status"] not in {"running", "paused", "stopping"} for r in rows):
                return {"threads": rows, "events": events, "cursor": events[-1]["seq"] if events else after}
            store.wait_change(revision, remaining)

    def control_thread(
        self, session_id, action, thread_id, *, turn_id="", message="", question_id="", after=0, limit=50, timeout=0
    ):
        if action in {"send", "close"} and not is_main_thread():
            # 与卡片的点击在同一线程依序解析最新轮次并派发，避免两次发送同时选中旧基线。
            launch = partial(
                self.control_thread,
                session_id,
                action,
                thread_id,
                turn_id=turn_id,
                message=message,
                question_id=question_id,
            )
            try:
                return self._call_on_manager_thread(launch)
            except TimeoutError as exc:
                raise ValueError(str(exc)) from exc

        store = self.thread_store
        if store is None or not session_id:
            raise ValueError("当前会话的子线程存储未就绪")
        row = store.lookup(session_id, thread_id, turn_id)
        inherited = False
        local_id = ""
        if row is None:
            local_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"drifox/subagent/{session_id}/{thread_id}"))
            row = store.lookup(session_id, local_id, turn_id)
            if row is not None:
                thread_id = local_id
            else:
                row = self.inherited_turn(session_id, thread_id, turn_id)
                inherited = row is not None
        if row is None:
            raise ValueError("当前会话未找到该子线程或轮次，请使用本会话或分支历史中派发工具返回的 thread_id")
        if action == "send" and not question_id and turn_id:
            # 显式轮次必须通过上述归属检查。普通消息沿当前会话的线程继续；
            # 尚未建立本地分支时，只能使用经过来源核验的继承检查点。
            latest = store.lookup(session_id, local_id if inherited else thread_id)
            if latest is not None:
                row = latest
                thread_id = latest["thread_id"]
                inherited = False
        run_id = row["turn_id"]
        active = {"running", "paused", "stopping"}
        if action == "wait":
            batch = self.wait_threads(session_id, [thread_id], turn_id=run_id, after=after, timeout=timeout)
            return {**batch["threads"][0], "events": batch["events"], "cursor": batch["cursor"]}
        if action == "status":
            return {
                **row,
                "questions": [q for q in store.questions(run_id) if q["answer"] is None]
                if row["status"] in {"running", "paused", "interrupted"}
                else [],
            }
        if action == "history":
            return {
                "thread": row,
                "partial_reply": store.partial_reply(run_id),
                "events": store.history(
                    row["session_id"],
                    thread_id,
                    max(0, after),
                    max(1, min(limit, 200)),
                    turn_id=run_id if inherited else "",
                ),
            }
        if inherited and action not in {"send", "fork"}:
            raise ValueError("这是从主对话继承的轮次，可用 send 或 fork 在当前分支继续")
        if inherited and row["status"] in active:
            raise ValueError("原会话的轮次尚在执行，请在完成后从该轮继续")
        closed = store.is_closed(row["thread_id"])
        if action == "close":
            executor = self._running_tasks.get(run_id)
            if not closed and row["status"] in active and executor is None:
                raise ValueError("轮次正在其他窗口运行或正在收尾")
            store.close(row["thread_id"], run_id, message)
            if not closed and executor is not None and row["status"] in {"running", "paused"}:
                executor.cancel(message or "父会话已关闭子代理")
            return {"thread_id": thread_id, "closed": True}
        if closed and action != "fork":
            raise ValueError("子代理已关闭")
        if question_id:
            if action != "send":
                raise ValueError("只有 send 可以回答问题")
            store.answer_question(session_id, run_id, question_id, message)
            mark_answered = getattr(self._parent_session, "mark_mail_answered", None)
            if callable(mark_answered):
                try:
                    mark_answered(session_id, question_id)
                except Exception as exc:  # noqa: BLE001 - 答复已保存，不能让客户端重复发送
                    logger.warning(f"[SubAgentManager] 更新答复状态失败: {exc}")
            receipt = {"thread_id": thread_id, "turn_id": run_id, "answered": question_id}
            if row["status"] == "interrupted" and all(q["answer"] is not None for q in store.questions(run_id)):
                try:
                    receipt.update(self.control_thread(session_id, "resume", thread_id, turn_id=run_id))
                except ValueError as exc:
                    receipt["resume_error"] = str(exc)
            return receipt
        if action == "send" and not message.strip():
            raise ValueError("请提供后续任务消息")
        if action == "send" and row["status"] in {"running", "paused"}:
            if store.enqueue(run_id, message.strip()):
                return {"thread_id": thread_id, "turn_id": run_id, "queued": True}
            # 完成事件已经关闭收件箱时，worker 的下一条 SQL 可能尚未同步终态。
            store.settle_final(run_id)
            row = store.lookup(session_id, thread_id, run_id)
        executor = self._running_tasks.get(run_id)
        if action in {"pause", "resume", "stop"} and row["status"] in active:
            if executor is None or row["status"] == "stopping":
                raise ValueError("轮次正在收尾或正在其他窗口运行")
            if action == "stop":
                executor.cancel()
                status = "stopping"
            elif action == "pause" and executor.pause():
                status = "paused"
            elif action == "resume" and executor.resume():
                status = "running"
            else:
                raise ValueError("当前状态无法执行该操作")
            store.status(run_id, status)
            return store.lookup(session_id, thread_id, run_id)
        if action not in {"send", "resume", "fork", "retry"}:
            raise ValueError("当前状态无法执行该操作")
        if row["status"] in active:
            raise ValueError("请等待当前轮次结束后再派发后续轮次")
        if action == "resume" and row["status"] not in {"interrupted", "cancelled", "error"}:
            raise ValueError("该轮次已经完成，可使用 send 追问")
        if action in {"send", "fork"} and not message.strip():
            raise ValueError("请提供后续任务消息")
        cwd = self._session_workdir(session_id)
        if row["cwd"] != str(cwd or ""):
            raise ValueError("请切回子线程创建时的工作目录")
        history = store.messages(run_id)
        if not history and action != "retry":
            raise ValueError("该轮次尚无可恢复的检查点，可使用 retry 重新派发")
        if action == "retry":
            history = history[: row["initial_size"] - 1] if row["initial_size"] else None
        elif action == "resume":
            pending, _ = store.pending(run_id)
            history.extend(pending)
            consumed = {m.get("_parent_question_id") for m in history}
            for q in store.questions(run_id):
                if q["event_id"] in consumed:
                    continue
                if q["answer"] is None and row["status"] == "interrupted":
                    raise ValueError(f"请先用 send 回答问题 {q['event_id']}：{q['body']}")
                if q["answer"] is not None:
                    history.append(
                        {
                            "role": "user",
                            "content": f"之前的问题：{q['body']}\n父会话答复：{q['answer']}",
                            "_parent_question_id": q["event_id"],
                        }
                    )
        agent = self._agent_manager.get_agent(row["agent"])
        external = bool(agent and getattr(agent, "executor", None) and agent.is_external())
        model = row["model"]
        if external:
            config = {"model": model}
        else:
            config = self._get_llm_config(session_id) if self._parent_session else self._get_llm_config()
        current_model = (config or {}).get("模型名称") or (config or {}).get("model")
        if not external and model and (":" in model or current_model != model):
            config = self._model_config_for(model) if self._model_config_for else None
            if not config:
                raise ValueError(f"找不到子线程使用的模型配置 {model}")
        new_id = str(uuid.uuid4())
        branch = new_id if action == "fork" else thread_id
        if inherited and action == "send":
            branch = local_id
        ok = self.execute_task(
            task_id=new_id,
            agent_name=row["agent"],
            task_description=message.strip()
            or (row["prompt"] if action == "retry" else "请从最近一次检查点继续任务。"),
            thread_id=branch,
            parent_thread_id=thread_id if inherited or action == "fork" else row["parent_id"],
            source_turn=run_id,
            thread_history=history,
            session_id=session_id,
            llm_config=config,
            model=model,
        )
        if not ok:
            raise ValueError((self._finished_tasks.get(new_id) or {}).get("error") or "轮次派发失败")
        return {"thread_id": branch, "turn_id": new_id, "task_id": new_id, "task_ids": [new_id]}

    def get_running_tasks(self) -> List[str]:
        """获取正在运行的任务ID列表"""
        return list(self._running_tasks)

    def list_active_tasks(self) -> List[Dict[str, str]]:
        """按新到旧列出追问、重试对应的线程。引用跳转不读取结果或日志。"""
        return [
            {"task_id": key, "thread_id": self._task_thread_ids.get(key) or key}
            for key in reversed(self.get_running_tasks())
        ]

    def get_finished_tasks(self) -> List[str]:
        """在完成信号到达前轮询时，先把已退出的执行器归档。"""
        finished = []
        for task_id in tuple(self._running_tasks):
            executor = self._running_tasks.get(task_id)
            if executor is None or not executor.isFinished() or task_id in self._archived_frozen:
                continue
            result = executor.last_result or ""
            error = executor.execution_error or ""
            session_id = getattr(executor, "_task_session_id", "") or self._default_session_id()
            logs = executor.get_logs()
            if self._running_tasks.get(task_id) is not executor:
                continue
            entry = self._finished_tasks.get(task_id)
            if entry is None:
                entry = {
                    "agent_name": executor.agent_name,
                    "display_name": getattr(executor, "display_name", executor.agent_name),
                    "task_description": executor.task_description,
                }
            entry.setdefault("session_id", session_id)
            entry.setdefault("logs", logs)
            entry.setdefault("tool_call_count", executor.tool_call_count)
            entry.setdefault("elapsed_seconds", int(time.time() - executor.start_time) if executor.start_time else 0)
            entry["result"] = _cap_text(result, _ARCHIVED_RESULT_MAX_CHARS, "归档结果")
            entry["error"] = error
            self._finished_tasks[task_id] = entry

            # 兜底路径也保留数据库全文，只在写入成功后记录已归档。
            if self._save_task_to_store(
                task_id,
                executor.agent_name,
                executor.task_description,
                "finished",
                result,
                error,
                logs,
                session_id=session_id,
            ):
                self._archived_frozen.add(task_id)
            self._running_tasks.pop(task_id, None)
            finished.append(task_id)
        return finished

    def cancel_all(self, reason="Task cancelled: window closed", *, persist=True):
        """取消所有运行中的子智能体任务 + 停止 Stall 检测器

        用于窗口关闭时清理当前窗口的所有子智能体任务，防止线程泄漏。
        """
        # 先停止 stall 检测器，避免在取消过程中触发额外的回调
        self.stop_stall_detector()

        # 取消所有运行中的任务
        for task_id in list(self._running_tasks.keys()):
            try:
                executor = self._running_tasks[task_id]
                agent_name = executor.agent_name
                task_description = executor.task_description
                logs = executor.get_logs()
                task_session_id = getattr(executor, "_task_session_id", "") or self._default_session_id()

                # 写入 finished_tasks（与 _check_stalled_tasks / cancel_task 一致）
                error_msg = reason
                # 标记取消并透传真因（线程在下一次检查点退出）
                try:
                    executor.cancel(error_msg)
                except TypeError:
                    executor.cancel()
                # 此后执行器可能仍阻塞在网络调用。由连接在撤销存储能力前完成结算，
                # 晚到的线程回调不得覆盖取消状态或再写入已经关闭的数据库。
                self._settled_tasks.add(task_id)
                if hasattr(executor, "set_log_store_callback"):
                    executor.set_log_store_callback(None)
                if self.thread_store is not None:
                    executor.thread_store = None
                if not persist:
                    # 主动停用插件时能力已撤销。下一代服务在取得新授权后再对账。
                    continue
                if self.thread_store is not None:
                    if not self.thread_store.finish(task_id, "cancelled", error_msg):
                        # 线程已成功提交终态，只有 UI 回调尚未处理。
                        continue
                self._finished_tasks[task_id] = {
                    "result": "",
                    "error": error_msg,
                    "agent_name": agent_name,
                    "display_name": getattr(executor, "display_name", agent_name),
                    "task_description": task_description,
                    "session_id": task_session_id,
                    "logs": logs,
                }
                # 保存到数据库
                self._save_task_to_store(
                    task_id,
                    agent_name,
                    task_description,
                    "cancelled",
                    "",
                    error_msg,
                    logs,
                    session_id=task_session_id,
                )
                # 先摘掉执行器，避免同步的归档订阅者把 cancelled 改写为 finished。
                self._running_tasks.pop(task_id, None)
                try:
                    self.task_finished.emit(task_id, "")
                except Exception:
                    pass
            except Exception as e:
                logger.warning(f"[SubAgentManager] cancel_all: 取消任务 {task_id} 时出错: {e}")

        self._running_tasks.clear()

    def _archive_task(self, task_id, result):
        """即使没有面板订阅，也要归档并释放已结束的执行器。"""
        executor = self._running_tasks.get(task_id)
        if executor is not None:
            self.mark_task_finished(task_id, result, getattr(executor, "_execution_error", None) or "")

    def mark_task_finished(self, task_id: str, result: str, error: str = "") -> Dict:
        """任务完成归档：写入内存 _finished_tasks，并把数据库状态推进到 finished。

        数据库在运行期间由 executor 实时日志回调持续写 running 状态；本方法是
        正常完成路径上唯一把 DB 推进到 finished 的入口。若缺失，get_task_logs
        查库命中 running 即返回，会话卡片（SubAgentSessionCard）会永远显示
        「执行中」，工具数/耗时冻结在最后一条日志时刻。

        Returns:
            Dict: {agent_name, task_description, session_id} 供批次汇总/流式注入使用
        """
        executor = self._running_tasks.pop(task_id, None)
        if executor is not None:
            agent_name = executor.agent_name
            task_description = executor.task_description
            task_session_id = getattr(executor, "_task_session_id", "") or self._default_session_id()
            logs = executor.get_logs()
            summary = executor.get_summary()
            final_error = error or ""
        else:
            # executor 已被其他路径归档（get_finished_tasks / DAG 提前删除），
            # 从已有条目恢复字段；条目可能已带更准的 error（如 DAG 跳过信息），不覆盖
            existing = self._finished_tasks.get(task_id, {})
            agent_name = existing.get("agent_name", "")
            task_description = existing.get("task_description", "")
            task_session_id = existing.get("session_id", "")
            logs = existing.get("logs")
            summary = None
            final_error = existing.get("error") or (error or "")

        if task_id in self._finished_tasks:
            entry = self._finished_tasks[task_id]
            # [H5-2] 内存归档截 32KB；DB 侧 update_status 仍传全文（见下），
            # UI 读取 DB 优先无感。唯一退化场景：DB 写失败时 UI 回退到内存
            # 归档，「查看结果」会变短（32KB + 提示文案）——此为本改动唯一
            # 行为差异，仅在 storage.db 不可用/写失败时出现。
            entry["result"] = _cap_text(result, _ARCHIVED_RESULT_MAX_CHARS, "归档结果")
            if not entry.get("error"):
                entry["error"] = final_error
            entry.setdefault("agent_name", agent_name)
            if summary and summary.get("display_name"):
                entry["display_name"] = summary["display_name"]
            entry.setdefault("task_description", task_description)
            entry.setdefault("session_id", task_session_id)
            if logs:
                entry.setdefault("logs", logs)
        else:
            self._finished_tasks[task_id] = {
                # [H5-2] 同上：内存归档截 32KB，DB 全文无感
                "result": _cap_text(result, _ARCHIVED_RESULT_MAX_CHARS, "归档结果"),
                "error": final_error,
                "display_name": (summary or {}).get("display_name") or agent_name,
                "agent_name": agent_name,
                "task_description": task_description,
                "session_id": task_session_id,
                "logs": logs or [],
                "tool_call_count": (summary or {}).get("tool_call_count", 0),
                "elapsed_seconds": (summary or {}).get("elapsed_seconds", 0),
            }

        # 落库用部分更新语义（None 字段不覆盖）：executor 缺席时 summary 传 None，
        # 保留运行期最后写入的 tool_call_count/elapsed_seconds，避免被清空
        if self._task_store is not None:
            try:
                saved = self._task_store.update_status(
                    task_id,
                    "finished",
                    result,
                    final_error,
                    logs,
                    summary,
                    **({"event_logs": True} if self.thread_store is not None else {}),
                )
                if saved is not False:
                    self._archived_frozen.add(task_id)
            except Exception as e:
                logger.warning(f"[SubAgentManager] mark_task_finished 落库失败: {e}")

        return {
            "agent_name": agent_name,
            "task_description": task_description,
            "session_id": task_session_id,
        }

    def _sync_finished(self):
        # 实时日志在任务结束前会写入 running。先处理已结束但未归档的任务，再查库。
        if any(ex.isFinished() and tid not in self._archived_frozen for tid, ex in tuple(self._running_tasks.items())):
            self.get_finished_tasks()

    def _stored_task(self, task_id, row, *, latest=False):
        """工具按 ID 和卡片按会话读取同一存储，保留各自的结果字段位置。"""
        session_id = row.get("session_id", "")
        agent_name = row.get("agent_name", "")
        summary = dict(row.get("summary") or {})
        if not summary.get("display_name"):
            summary["display_name"] = self._preset_label(agent_name or summary.get("agent_name", ""))
        turn = self.thread_store.find_turn(session_id, task_id) if self.thread_store else None
        status = turn["status"] if turn else row.get("status", "" if latest else "unknown")
        summary["status"] = status
        data = {
            "task_id": task_id,
            "summary": summary,
            "logs": self._with_partial_reply_logs(task_id, row.get("logs", []), status),
            "found": True,
            "status": status,
            "agent_name": agent_name,
            "session_id": session_id,
        }
        if latest:
            for field in ("task_id", "agent_name", "task_description", "result", "error"):
                summary.setdefault(field, row.get(field, ""))
        else:
            summary["task_id"] = summary.get("task_id") or task_id
            summary["task_description"] = summary.get("task_description") or row.get("task_description", "")
            for field in ("task_description", "result", "error"):
                data[field] = row.get(field, "")
        return data

    def get_task_logs(self, task_id: str) -> Dict:
        """获取指定任务的完整日志和摘要。"""
        self._sync_finished()
        if self._task_store is not None and (row := self._task_store.get(task_id)):
            if row.get("status") == "finished":
                self._archived_frozen.add(task_id)
            return self._stored_task(task_id, row)
        return self._memory_task(task_id, with_log=True)

    def _memory_task(self, task_id, *, with_log):
        executor = self._running_tasks.get(task_id)
        if executor is not None:
            summary = dict(executor.get_summary())
            summary["status"] = "running"
            return {
                "summary": summary,
                "logs": executor.get_logs() if with_log else [],
                "found": True,
                "status": "running",
                "session_id": getattr(executor, "_task_session_id", ""),
            }

        # 检查已完成的任务（内存）
        task_info = self._finished_tasks.get(task_id)
        if task_info is not None:
            return {
                "summary": {
                    "task_id": task_id,
                    "agent_name": task_info.get("agent_name", ""),
                    "display_name": task_info.get("display_name")
                    or self._preset_label(task_info.get("agent_name", "")),
                    "task_description": task_info.get("task_description", ""),
                    "result": task_info.get("result", ""),
                    "error": task_info.get("error", ""),
                    "tool_call_count": task_info.get("tool_call_count", 0),
                    "elapsed_seconds": task_info.get("elapsed_seconds", 0),
                },
                "logs": task_info.get("logs", []) if with_log else [],
                "found": True,
                "status": "finished",
                "session_id": task_info.get("session_id", ""),
            }

        return {"summary": {}, "logs": [], "found": False, "status": "unknown"}

    def latest_task_for_session(self, session_id: str) -> Dict:
        """该会话最近一个任务（会话卡显示时恢复内容）。

        优先级：插件表（更新最全，跨重启仍在）> 内存运行中 > 内存归档。
        返回值与 ``get_task_logs`` 同形，可直接灌给会话卡。
        """
        if session_id and self._task_store is not None:
            row = self._task_store.latest_for_session(session_id)
            if row and row.get("task_id"):
                return self._stored_task(row["task_id"], row, latest=True)

        for task_id, executor in reversed(tuple(self._running_tasks.items())):
            if not session_id or getattr(executor, "_task_session_id", "") in (session_id, ""):
                task = self._memory_task(task_id, with_log=True)
                if task["found"]:
                    return dict(task, task_id=task_id, agent_name=getattr(executor, "agent_name", ""))

        for task_id, info in reversed(tuple(self._finished_tasks.items())):
            if not session_id or info.get("session_id", "") == session_id:
                task = self._memory_task(task_id, with_log=True)
                if task["found"]:
                    return dict(task, task_id=task_id, agent_name=info.get("agent_name", ""))
        return {"found": False}

    def _status_details(self, task_ids, with_log, with_result):
        store, threads = self._task_store, self.thread_store
        # 旧任务存储只实现 get；日志模式仍需补齐每轮的流式片段。
        shared_db = threads is None or getattr(threads, "db", None) is getattr(store, "_db", None)
        if with_log or (store is not None and not (isinstance(store, SubAgentTaskStore) and shared_db)):
            for tid in task_ids:
                yield tid, self.get_task_logs(tid)
            return
        self._sync_finished()
        # 批量读取的摘要和结果限制在 256 KiB，按请求顺序还原重复 ID。
        size = 16
        for offset in range(0, len(task_ids), size):
            ids = task_ids[offset : offset + size]
            rows = store.status_rows(ids, threads, with_result) if store is not None else {}
            for tid in ids:
                row = rows.get(tid)
                if row is None and store is not None and len(ids) > 1:
                    row = store.status_rows((tid,), threads, with_result).get(tid)
                if row is None:
                    yield tid, self._memory_task(tid, with_log=False)
                else:
                    row["summary"] = SubAgentTaskStore._load(row["summary"], {})
                    row["found"] = True
                    yield tid, row

    def get_tasks_status_with_details(
        self, task_ids: List[str], with_log: bool = False, with_result: bool = True, session_id: str = None
    ) -> ToolResult:
        """获取指定任务的详细状态（按 task_id 精确查询，无会话限制）

        与 get_all_active_tasks_with_details 不同，本方法用于按 explicit task_id
        查询特定任务，因此不执行会话隔离。只要 task_id 存在就能查到结果。

        Args:
            session_id: 保留参数（不再用于会话隔离），兼容历史调用方
        """
        tasks_info = []
        for tid, task_data in self._status_details(task_ids, with_log, with_result):
            if not task_data.get("found"):
                tasks_info.append(
                    {
                        "task_id": tid,
                        "status": "unknown",
                        "agent": "",
                    }
                )
                continue

            status = task_data.get("status", "unknown")
            task_info = {
                "task_id": tid,
                "status": status,
                "agent": task_data.get("summary", {}).get("agent_name", task_data.get("agent_name", "")),
            }

            # 显式按 ID 查询始终返回完整结果（不应用 _already_queried 限制）
            # _already_queried 仅在 get_all_active_tasks_with_details 无条件返回时生效

            # running / finishing：任务还没结束，注入 _hint 提醒调用方不要重复查询
            if status == "running":
                summary = task_data.get("summary", {}) or {}
                elapsed = summary.get("elapsed_seconds", 0) or 0
                tool_calls = summary.get("tool_call_count", 0) or 0
                task_info["tool_call_count"] = tool_calls
                task_info["_hint"] = (
                    f"⏳ 该任务还在后台运行中（已用时 {elapsed}s，已调用 {tool_calls} 次工具）。"
                    "**请勿重复调用 subagent_status 等待结果**——"
                    "任务完成后系统会自动通过 `[后台任务状态]` 用户消息通知，"
                    "届时再调用本工具获取详细结果。"
                )

            # 是否包含结果
            if with_result:
                result = task_data.get("result") or task_data.get("summary", {}).get("result", "")
                error = task_data.get("error") or task_data.get("summary", {}).get("error", "")
                if result:
                    # [H5-3] 本路径结果直接注入父对话上下文（LLM 可见），无上限
                    # 会灌爆主对话；16KB 足够还原结论，全文应落盘后用 read 取回。
                    task_info["result"] = _cap_text(result, _INJECTED_RESULT_MAX_CHARS, "注入上下文的结果")
                if error:
                    task_info["error"] = error

            # 是否包含日志
            if with_log:
                logs = task_data.get("logs", [])
                if logs:
                    task_info["logs"] = logs

            tasks_info.append(task_info)

        return ToolResult(True, content={"tasks": tasks_info})

    def get_all_active_tasks_with_details(
        self, with_log: bool = False, with_result: bool = True, session_id: str = None
    ) -> ToolResult:
        """获取当前会话任务的详细状态，同时包含运行中与已完成。

        默认按会话隔离；当前会话无任务且存在最近派发会话（交接切会话场景）时，
        回退到该会话取回后台结果，当前会话一旦有任务即恢复严格隔离。

        Args:
            with_log: 是否包含执行日志
            with_result: 是否包含执行结果
            session_id: 会话 ID，None 时使用 _current_session_id

        Returns:
            ToolResult: content={"tasks": [...]}
                - finished 任务：按"会话内只查一次"策略返回完整 result/error
                - running/finishing 任务：附带 _hint 提醒调用方不要重复查询
        """
        # 工具查询期间主线程可能归档其他执行器。先留住运行快照，再从归档中排除相同 ID。
        running = self._running_tasks.copy()
        finished = self._finished_tasks.copy()
        target_session = session_id or self._default_session_id()
        # 交接切会话后：新会话还没有自己的任务时，回退到最近派发任务的会话，
        # 让无参 subagent_status 能取回上一任的后台结果（同一段工作的延续）。
        # 当前会话一旦有任务即恢复严格隔离，不混入旧会话任务。
        if target_session and self._last_task_session_id != target_session:
            has_own = any(info.get("session_id", "") == target_session for info in finished.values()) or any(
                getattr(ex, "_task_session_id", "") == target_session for ex in running.values()
            )
            if not has_own and self._last_task_session_id:
                target_session = self._last_task_session_id
        tasks_info = []

        for task_id, task_info in finished.items():
            # 会话隔离：只返回当前会话的任务
            task_session = task_info.get("session_id", "")
            # 注意: 当 task_session 为空（旧记录/边缘情况）时，也视为不属于当前会话
            if target_session and task_session != target_session:
                continue

            # 跳过当前正在运行的任务（它们应该由 _running_tasks 处理）
            if task_id in running:
                continue

            task_entry = {
                "task_id": task_id,
                "session_id": task_session,
                "status": "finished",
                "agent": task_info.get("agent_name", ""),
                "task_description": task_info.get("task_description", ""),
            }

            # 状态查询不能消耗首次读取结果的机会。标记与归档同生共灭，空会话查询另计。
            queried = "_queried" if target_session else "_queried_unscoped"
            if task_info.get(queried):
                task_entry["_already_queried"] = True
                task_entry["_message"] = "已查询过结果，可通过 id 再次查询"
                tasks_info.append(task_entry)
                continue

            if with_result:
                task_info[queried] = True
                result = task_info.get("result", "") or ""
                error = task_info.get("error", "") or ""
                if result:
                    # [H5-3] 与 get_tasks_status_with_details 同标准：本路径结果
                    # 直接注入父对话上下文（LLM 可见），16KB 上限防灌爆。
                    # [T26] 输入是内存归档文本（H5-2 已截 32KB），其「原长」是
                    # 下界非真值——文案必须让 LLM 知道这点，否则会低估全文规模
                    # 而放弃 read 落盘文件。
                    if len(result) > _INJECTED_RESULT_MAX_CHARS:
                        task_entry["result"] = (
                            result[:_INJECTED_RESULT_MAX_CHARS]
                            + f"\n…[结果已截断：归档层原长 {len(result)} 字符，原始全文可能更长]"
                        )
                    else:
                        task_entry["result"] = result
                if error:
                    task_entry["error"] = error
            if with_log:
                logs = task_info.get("logs", [])
                if logs:
                    task_entry["logs"] = logs

            tasks_info.append(task_entry)

        # 补充：运行中的任务也一并返回，附带 _hint 提醒调用方不要重复轮询
        for task_id, executor in running.items():
            # 会话隔离
            if target_session:
                task_session = getattr(executor, "_task_session_id", "")
                if task_session != target_session:
                    continue

            try:
                summary = executor.get_summary() or {}
            except Exception:
                summary = {}
            elapsed = summary.get("elapsed_seconds", 0) or 0
            tool_calls = summary.get("tool_call_count", 0) or 0
            status = "running" if executor.isRunning() else "finishing"

            task_entry = {
                "task_id": task_id,
                "session_id": getattr(executor, "_task_session_id", ""),
                "status": status,
                "agent": summary.get("agent_name", ""),
                "task_description": summary.get("task_description", ""),
                "elapsed_seconds": elapsed,
                "tool_call_count": tool_calls,
                "_hint": (
                    f"⏳ 该任务还在后台运行中（已用时 {elapsed}s，已调用 {tool_calls} 次工具）。"
                    "**请勿重复调用 subagent_status 等待结果**——"
                    "任务完成后系统会自动通过 `[后台任务状态]` 用户消息通知，"
                    "届时再调用本工具获取详细结果。"
                )
                if status == "running"
                else "",
            }

            if with_log:
                try:
                    logs = executor.get_logs()
                except Exception:
                    logs = []
                if logs:
                    task_entry["logs"] = logs

            tasks_info.append(task_entry)

        return ToolResult(True, content={"tasks": tasks_info})


def create_manager(backend: Any = None, caps: Any = None, *, parent=None) -> SubAgentManager:
    """服务按父连接创建实例，已有的独立调用方仍可传入 backend。"""
    if parent is not None:
        backend = parent

    def _get_llm_config(sid="") -> Dict:
        saved = ""
        if caps is not None and "plugin.config.read" in caps:
            try:
                saved = str(caps["plugin.config.read"]("subagent_model", "") or "")
            except Exception as e:  # noqa: BLE001 - 配置读取失败回退当前模型
                logger.warning(f"[SubAgentManager] 插件默认模型读取失败: {e}")
        if caps is not None:
            if saved and "model.config_for" in caps:
                try:
                    resolved = caps["model.config_for"](saved)
                except Exception as e:  # noqa: BLE001 - 解析失败回退当前模型
                    logger.warning(f"[SubAgentManager] 子代理默认模型解析失败: {e}")
                    resolved = None
                if resolved:
                    return resolved
            if parent and sid:
                return parent.config(sid)
            if "model.config" in caps:
                try:
                    current = caps["model.config"]()
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"[SubAgentManager] 当前模型配置读取失败: {e}")
                    current = None
                if current:
                    return current
        return {}

    manager = SubAgentManager(
        agent_manager=getattr(backend, "agent_manager", None),
        tool_resources=getattr(backend, "tool_resources", None),
        get_llm_config=_get_llm_config,
    )
    if caps is not None and "plugin.config.read" in caps:
        manager._plugin_config_read = caps["plugin.config.read"]
    if caps is not None and "model.config_for" in caps:
        manager._model_config_for = caps["model.config_for"]
    if callable(getattr(backend, "get_current_session", None)):
        manager._current_session = backend.get_current_session
        manager._session_storage = getattr(backend, "get_session_storage", None)
        manager._active_session_id = lambda: getattr(backend.get_current_session(), "session_id", "")

    # 与 ui_core._engine_busy 同源：优先按目标会话 runner 引擎判忙（并发会话不串判据），
    # 拿不到 session_id 时退回窗口当前引擎。
    def _engine_busy_for(sid: str = "") -> bool:
        if sid:
            checker = getattr(backend, "_internal_delivery_is_busy", None)
            if callable(checker):
                try:
                    return bool(checker(sid))
                except Exception:  # noqa: BLE001 - 回退窗口当前引擎
                    pass
        return bool(getattr(getattr(backend, "chat_engine", None), "is_streaming", False))

    manager._parent_session = parent
    manager._engine_busy_getter = parent.busy if parent else _engine_busy_for
    return manager
