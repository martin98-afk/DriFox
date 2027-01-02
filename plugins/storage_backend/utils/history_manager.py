# -*- coding: utf-8 -*-
"""
会话历史管理器 - 解决 issue #374

从 JSON 存储迁移到 SQLite 存储，提供：
- 原子性写入
- 并发支持
- 损坏隔离
- 增量更新
"""

import copy
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
import zipfile
from contextlib import contextmanager
from datetime import datetime
from functools import cached_property
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from weakref import WeakValueDictionary

import orjson as json
from loguru import logger
from ..dependencies import dispatch
from .project_operations import ProjectOperations

from ..dependencies import engine_messages
from ..dependencies import base_tokens
from ..store.archive_codec import (
    ARCHIVE_SUFFIX,
    archive_paths,
    archive_stem,
    read_archive_header,
    read_session_archive,
    write_session_archive,
)
from ..store.session_repository import (
    FrontendWriteConflict,
    SessionWriteConflict,
    check_frontend_reply,
    extract_last_user_ts,
)
from ..dependencies import contracts
from . import history_storage

SessionBranchSaveCapability = contracts.SessionBranchSaveCapability
SessionBulkFullReadCapability = contracts.SessionBulkFullReadCapability
SessionChangeCapability = contracts.SessionChangeCapability
SessionFullReadCapability = contracts.SessionFullReadCapability
SessionHeaderCapability = contracts.SessionHeaderCapability
SessionSearchCapability = contracts.SessionSearchCapability
SessionStreamCapability = contracts.SessionStreamCapability
SessionWindowCapability = contracts.SessionWindowCapability

from ..dependencies import base_resources, base_paths


# 混合列表发生普通会话写入后，暂存仍有效的普通行。下次读取时单独重算团队。
_PENDING_PLAIN_ROWS = ("merge_plain", None)


def parse_team_members_snapshot(snap_raw: str) -> List[Dict]:
    """解析团队会话落库的 team_members 快照 JSON → 成员记录列表。

    兼容两种形态（T3 快照升级前后）：
    - 老格式 `'["build","plan"]'`（str 元素）→ {"agent_name": s, "window_id": ""}
    - 新格式 `'[{"agent_name":"build","window_id":"win_01"}]'`（dict 元素）→
      保留 window_id（同角色多成员按 window_id 区分）

    Args:
        snap_raw: 快照 JSON 字符串（可能为空串 / 非法 JSON / 非 list）

    Returns:
        去重后的成员记录列表；解析失败返回空列表
    """
    if not snap_raw:
        return []
    try:
        parsed = json.loads(snap_raw)
    except Exception:
        return []
    if not isinstance(parsed, list):
        return []
    out: List[Dict] = []
    seen = set()
    for item in parsed:
        if isinstance(item, dict):
            rec = {
                "agent_name": str(item.get("agent_name") or "").strip(),
                "window_id": str(item.get("window_id") or "").strip(),
                "model_profile": str(item.get("model_profile") or "").strip(),
            }
        else:
            rec = {"agent_name": str(item).strip(), "window_id": "", "model_profile": ""}
        key = (rec["agent_name"], rec["window_id"], rec["model_profile"])
        if rec["agent_name"] and key not in seen:
            seen.add(key)
            out.append(rec)
    return out


# 「API 权威上下文占用」相关字段。保存链必须原样透传，否则历史会话加载后
# 只剩本地估算（与真实差几倍）。None 语义 = 调用方未提供 → 保留会话现有值。
_API_USAGE_FIELDS = (
    "last_api_prompt_tokens",
    "last_api_message_count",
    "last_api_prompt_from_usage",
    "token_calibration",
    "token_calibration_model",
)


def _clean_orphan_tool_calls(messages: List[Dict]) -> List[Dict]:
    """清理消息列表中的孤立 tool_calls（没有对应 tool 结果的 tool_call）

    这是持久化前的守门员：无论内部数据流经过多少层变换，
    在落地前统一移除 orphan，保证下一轮加载时消息天然干净。

    逻辑同 ModelExchange._fix_tool_result_order，但作为独立函数
    放在持久化层，不依赖 worker 上下文。
    """
    # 收集所有有效的 tool_call_id（来自 tool 消息）
    valid_ids = {
        msg.get("tool_call_id", "") for msg in messages if msg.get("role") == "tool" and msg.get("tool_call_id")
    }

    if not valid_ids:
        # 没有任何 tool 消息时，检查是否存在带 tool_calls 的 assistant 消息
        has_orphan = any(msg.get("role") == "assistant" and msg.get("tool_calls") for msg in messages)
        if has_orphan:
            cleaned = []
            for msg in messages:
                if msg.get("role") == "assistant" and msg.get("tool_calls"):
                    msg = dict(msg)
                    msg.pop("tool_calls", None)
                    if msg.get("content") is None:
                        msg["content"] = ""
                cleaned.append(msg)
            return cleaned
        return messages

    # 清理每个 assistant 消息中的孤立 tool_calls
    cleaned = []
    for msg in messages:
        if msg.get("role") != "assistant" or not msg.get("tool_calls"):
            cleaned.append(msg)
            continue

        tool_calls = msg["tool_calls"]
        # 只保留有对应结果的 tool_call
        kept = [tc for tc in tool_calls if tc.get("id") in valid_ids]

        if not kept:
            # 全被移除了，去掉 tool_calls 字段
            msg = dict(msg)
            msg.pop("tool_calls", None)
            if msg.get("content") is None:
                msg["content"] = ""
        else:
            # 部分保留：只保留有对应结果的 tool_call
            msg = dict(msg)
            msg["tool_calls"] = kept

        cleaned.append(msg)

    # 反向清理孤儿 tool 消息（结果存在，但之前的 assistant 均未声明该 id）。
    # 逻辑同 ModelExchange._fix_tool_result_order 第三步，保证持久化后的历史
    # 不会触发 MiniMax 2013（tool result's tool id not found）。
    final_messages = []
    declared_ids: set = set()
    for msg in cleaned:
        role = msg.get("role")
        if role == "assistant":
            for tc in msg.get("tool_calls") or []:
                tc_id = tc.get("id", "")
                if tc_id:
                    declared_ids.add(tc_id)
            final_messages.append(msg)
        elif role == "tool":
            tc_id = msg.get("tool_call_id", "")
            if tc_id and tc_id not in declared_ids:
                continue
            final_messages.append(msg)
        else:
            final_messages.append(msg)

    return final_messages


# 预编译文件名清理正则
_SANITIZE_FILENAME_PATTERN = re.compile(r'[<>:"/\\|?*]')


def merge_session_messages(messages: List[Dict]) -> List[Dict]:
    # 持久化必须看到任意历史编辑，不能复用仅检查尾部窗口的显示缓存。
    normalize = engine_messages.normalize_message
    return [item for msg in messages or [] if (item := normalize(msg))]


def extract_message_preview(messages: List[Dict], max_len: int = 50) -> str:
    """从消息列表中提取预览文本（用于历史列表展示，避免遍历完整消息）"""
    if not messages:
        return ""
    for msg in reversed(messages):
        # 跳过 hook 消息（role=user 但带 _hook_event），避免预览显示 hook 内容
        if msg.get("_hook_event"):
            continue
        role = msg.get("role", "")
        content = msg.get("content", "")
        if role == "user" and content:
            if isinstance(content, list):

                content = engine_messages.content_to_text(content)
            return content[:max_len].strip() + ("..." if len(content) > max_len else "")
    return ""


def sanitize_filename(name: str) -> str:
    """移除文件名中不合法的字符"""
    return _SANITIZE_FILENAME_PATTERN.sub("_", name)


# ============================================================
# 异步归档扫描（性能优化）
# ============================================================
#
# 历史问题：归档页（"项目一多"）卡顿的根因是主线程同步读取+解析 N 个
# JSON 文件。即便 N=200 也会在慢盘/网络盘/AV 扫描场景下卡 0.5-2s。
# 优化：把 glob + stat + 读 + 解析全部搬到后台 QRunnable，缓存按 mtime 失效，
# 主线程仅接收最终 enriched_list 一次性渲染。
#
# request_id 机制：每次扫描自增 ID，主线程对比当前 ID 丢弃过期结果，
# 防止快速来回切换 tab 导致旧数据覆盖新数据。


def _build_archive_preview(messages: List[Dict], max_len: int = 50) -> str:
    """从消息列表中提取归档预览文本（与 history_card.get_message_preview 等价，
    保持单点定义以避免循环依赖）。"""
    if not messages:
        return ""
    for msg in reversed(messages):
        # 跳过 hook 消息（role=user 但带 _hook_event），避免预览显示 hook 内容
        if msg.get("_hook_event"):
            continue
        if msg.get("role") != "user":
            continue
        content = msg.get("content", "")
        if not content:
            continue
        if isinstance(content, list):
            content = " ".join(c.get("text", "") if isinstance(c, dict) else str(c) for c in content)
        return content[:max_len].strip() + ("..." if len(content) > max_len else "")
    return ""


class _ArchiveScanSignals:
    """归档扫描 worker 信号：用于从后台线程回到主线程交付结果。"""

    finished = dispatch.Event()  # request_id, enriched_list


# 归档元数据缓存上限。归档目录本身没有条数上限（文件只增不减），缓存若不封顶
# 会随归档数量线性增长；文件被删除时 _ArchiveScanTask 阶段 3 会反向对账 pop，
# 但那是「文件消失才释放」，不是上限。512 条 ≈ 300~400KB，超出按插入序淘汰
# 最旧条目，代价是下一轮扫描重读被淘汰的 JSON（后台线程，单文件毫秒级）。
_ARCHIVE_META_CACHE_MAX = 512


def _archive_meta_put(cache: Dict[str, Tuple[float, Dict]], key: str, value: Tuple[float, Dict]) -> None:
    """写入归档元数据缓存并按上限淘汰最旧条目。

    调用方必须已持有 cache_lock（threading.Lock 不可重入，故本函数不自锁）。
    已存在的 key 先 pop 再写，刷新插入序；淘汰按 dict 插入序 FIFO。
    """
    cache.pop(key, None)
    cache[key] = value
    while len(cache) > _ARCHIVE_META_CACHE_MAX:
        try:
            cache.pop(next(iter(cache)))
        except (StopIteration, KeyError):
            break


class _HistoryLoadSignals:
    """历史首次加载完成信号：后台预热线程 → 主线程（queued 连接）。

    欢迎卡片首屏走「快速路径」时不等待全量历史（5000 条查询在慢盘上实测
    500ms+），预热完成后再用该信号通知主线程软更新，补上全量口径的
    recent / top_by_count。
    """

    loaded = dispatch.Event()


class _ArchiveWriteSignals:
    """后台归档写盘 worker 信号：任务结束回主线程交付结果。

    归档的读全量 + 序列化 + 写归档 JSON + 删 SQLite 行都在后台线程完成
    （原实现全在主线程：大会话/多会话项目归档时 UI 冻结），主线程只做
    内存记录移除、缓存置脏与完成回调（切会话/刷新 UI）。
    """

    finished = dispatch.Event()  # task_id, archived_ids


class _ArchiveScanTask:
    """异步扫描归档目录的 QRunnable。

    工作流程（在后台线程）：
    1. listdir + stat 拿到所有归档文件的 mtime（不读内容）
    2. 对比 self._cache，mtime 未变 → 复用缓存
    3. mtime 变了或无缓存 → 解 header 行（jsonl.zst）或整读旧 JSON + 提取 preview
    4. 按 mtime 倒序排序后通过 signals.finished 发回主线程
    """

    def __init__(
        self,
        archive_dir: Path,
        cache: Dict[str, Tuple[float, Dict]],
        cache_lock: threading.Lock,
        request_id: int,
        signals: _ArchiveScanSignals,
    ) -> None:
        super().__init__()
        self._archive_dir = archive_dir
        self._cache = cache
        self._cache_lock = cache_lock
        self._request_id = request_id
        self._signals = signals

    def run(self) -> None:
        try:
            if not self._archive_dir.exists():
                self._signals.finished.emit(self._request_id, [])
                return

            try:
                files = archive_paths(self._archive_dir)
            except Exception as e:
                logger.warning(f"[ArchiveScan] 列出归档目录失败: {e}")
                self._signals.finished.emit(self._request_id, [])
                return

            if not files:
                self._signals.finished.emit(self._request_id, [])
                return

            # 阶段 1：批量取 mtime（只 stat，不读内容，AV 通常不拦）
            mtimes: Dict[str, float] = {}
            for fp in files:
                fp_str = str(fp)
                try:
                    mtimes[fp_str] = os.path.getmtime(fp)
                except OSError:
                    mtimes[fp_str] = 0.0

            enriched: List[Dict[str, Any]] = []
            # 阶段 2：在锁内依次判断：命中缓存则复用，否则读+解析
            for fp_str, mtime in mtimes.items():
                fp_path = Path(fp_str)
                info: Optional[Dict[str, Any]] = None
                need_read = True
                with self._cache_lock:
                    cached = self._cache.get(fp_str)
                    if cached and cached[0] == mtime:
                        info = cached[1]
                        need_read = False

                if not need_read and info is not None:
                    enriched.append(self._enrich_from_info(fp_str, fp_path, mtime, info))
                    continue

                # 缓存未命中或过期 → 读+解析（这是慢的部分，发生在后台线程）
                parsed = self._read_and_parse(fp_path)
                if parsed is None:
                    continue
                info = {
                    "session_id": parsed.get("session_id", ""),
                    "title": parsed.get("title", archive_stem(fp_path)[:50]),
                    "last_time": parsed.get("last_time", ""),
                    "message_count": parsed.get("message_count", 0),
                    "preview": parsed.get("preview", ""),
                    "project": parsed.get("project", ""),
                }
                with self._cache_lock:
                    _archive_meta_put(self._cache, fp_str, (mtime, info))
                enriched.append(self._enrich_from_info(fp_str, fp_path, mtime, info))

            # 阶段 3：反向对账——归档文件已删除的缓存条目清除（原实现只 add
            # 不 remove，文件删除后条目永驻：路径→(mtime, info) 慢速累积）。
            with self._cache_lock:
                for stale_key in set(self._cache.keys()) - set(mtimes.keys()):
                    self._cache.pop(stale_key, None)

            # 按修改时间倒序
            enriched.sort(key=lambda x: x.get("mtime", 0.0), reverse=True)
            self._signals.finished.emit(self._request_id, enriched)
        except Exception as e:
            logger.exception(f"[ArchiveScan] 扫描异常: {e}")
            self._signals.finished.emit(self._request_id, [])

    @staticmethod
    def _enrich_from_info(fp_str: str, fp_path: Path, mtime: float, info: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "path": fp_str,
            "name": fp_path.name,
            "session_id": info.get("session_id", ""),
            "title": info.get("title", archive_stem(fp_path)[:50]),
            "last_time": info.get("last_time", ""),
            "message_count": info.get("message_count", 0),
            "preview": info.get("preview", ""),
            "project": info.get("project", ""),
            "mtime": mtime,
        }

    @staticmethod
    def _read_and_parse(fp_path: Path) -> Optional[Dict[str, Any]]:
        """读取单个归档文件，提取卡片所需的轻量字段（新格式只解 header 行）。"""
        try:
            data = read_archive_header(fp_path)
        except Exception as e:
            logger.warning(f"[ArchiveScan] 读取失败: {fp_path}: {e}")
            return None

        if not isinstance(data, dict):
            return None

        messages = data.get("messages", []) or []
        msg_count = data.get(
            "message_count",
            sum(map(engine_messages.counts_as_session_input, messages)),
        )
        last_time = data.get("last_time") or data.get("saved_at", "")
        if data.get("archive_schema"):
            # 新格式 header 不含 messages：预览取写盘时预算好的 preview
            preview = data.get("preview") or _build_archive_preview(messages, 50)
        else:
            preview = _build_archive_preview(messages, 50)
        return {
            "session_id": data.get("session_id", ""),
            "title": data.get("title", archive_stem(fp_path)[:50]),
            "last_time": last_time,
            "message_count": msg_count,
            "preview": preview,
            "project": data.get("project", ""),
        }


def shared_history() -> "HistoryManager":
    """由存储插件持有进程内历史索引，窗口和会话插件共用。"""
    return HistoryManager.get_instance()


def flush_history_for_exit() -> bool:
    """只提交已有的历史队列，退出期间不能为了检查而打开数据库。"""
    history = HistoryManager._instance
    return history is None or history.flush_for_exit()


def pending_history_for_exit(store) -> dict:
    history = HistoryManager._instance
    return {} if history is None else history.pending_for_exit(store)


class _TurnVersion:
    """一次提问对应的正文版本。只跟随本轮已提交的写入前进。"""

    def __init__(self, value: str | None):
        self.value = value


def frontend_reference_rows(storage, limit):
    """Bounded public session reference items (never expose full message rows)."""
    limit = min(2000, max(1, int(limit)))
    sessions = None
    light = getattr(storage, "get_sessions_lightweight", None)
    if callable(light):
        try:
            sessions = light(limit=limit, project=None)
        except Exception as exc:
            logger.debug(f"[HistoryManager] lightweight reference query failed: {exc}")
    if sessions is None:
        fallback_limit = min(limit, 200)
        sessions = storage.get_all(limit=fallback_limit) or []
    items = []
    for row in sessions:
        if not isinstance(row, dict):
            continue
        sid = str(row.get("session_id") or "")
        if not sid:
            continue
        title = str(row.get("title") or "").strip() or "未命名会话"
        updated = str(row.get("updated_at") or row.get("timestamp") or "").strip()
        project = str(row.get("project") or "").strip()
        description = f"{project} · {updated}" if project and updated else (project or updated)
        items.append({
            "type": "session", "session_id": sid, "name": title, "description": description,
            "path": f"session://{sid}", "relative_path": title,
        })
    return items


class HistoryManager(ProjectOperations):
    """
    会话历史管理器（全局单例，跨窗口共享）

    使用 SQLite 进行持久化存储，同时维护内存缓存以提高读取性能。
    """

    _instance = None
    _instance_lock = threading.RLock()
    _on_change = None
    _change_queued = False

    @classmethod
    def get_instance(cls) -> "HistoryManager":
        """获取全局唯一的 HistoryManager 实例"""
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def __init__(self):
        self.archive_dir = base_paths.get_app_data_dir() / "archived"
        self.archive_dir.mkdir(parents=True, exist_ok=True)

        # 与 SQLite 轻量懒加载上限保持一致，避免首次加载后保存任意会话又截断。
        # 5000：旧值 500 会让更旧的会话彻底不出现在列表里（UI 只读内存、不分页）。
        # 轻量投影已剔除 system_prompt，单条约 0.16KB，5000 条常驻约 0.8MB，可接受。
        self._history_limit = 5000
        self._save_timer = None
        self._save_delay_ms = 1000

        # 延迟保存的待处理会话 ID
        self._pending_save_session_id: Optional[str] = None

        # SQLite 存储层
        self._session_store: Optional[Any] = None
        self._use_sqlite = False

        # 内存缓存
        self._history_by_id: Dict[str, Dict] = {}
        self._history_sessions: List[Dict] = []
        self._history_loaded = False  # 懒加载标记：首次访问 _history_sessions 时从 SQLite 加载
        # 变更签名优先使用 SQLite 连接版本和本地会话变更计数。
        # 其他 OS 进程提交后签名变化 → _reload_if_db_changed 触发重载，
        # 避免各窗口历史卡片/欢迎卡片互相陈旧、且重开也无法刷新。
        self._db_signature_stored: Optional[tuple] = None
        # 🛡️ H1（T4-TOP8）：保护懒加载"检查-加载"原子性的锁。
        # 后台预热线程与主线程首次访问可能并发进入 _ensure_history_loaded，
        # 必须串行化防止双重加载/读到半初始化 _history_sessions。
        self._history_load_lock = threading.Lock()
        # 整条记录的写入仍串行，过期判断只在同一会话内进行。
        self._save_write_lock = threading.Lock()
        # 🛡️ 内存缓存结构锁（跨窗口/跨线程）：HistoryManager 是全局单例，
        # 多标签页关窗时各自的后台 finalize 线程 + 主线程会并发
        # pop/insert `_history_sessions`。旧实现按「调用方传入的 index」
        # 定位替换，下标在并发插入下会漂移 → A 会话的消息被写进 B 会话记录
        # （标题保留、内容串台，2026-11-27 多标签页实机事故）。
        # 所有结构变更必须持此锁，且替换一律按 session_id 重新定位。
        self._history_lock = threading.RLock()
        # 日志引擎同步提交，只有失败的会话持有重试副本。不同会话不共享 pending。
        self._streaming_ids: set[str] = set()
        self._failed_records: dict[str, dict] = {}
        self._failed_parts: dict[str, list[tuple]] = {}
        self._retry_timer = None
        # 🛡️ 在飞写盘计数：_do_save 起线程前把自己登记进来，线程结束（含失败/早退）
        # 时注销。flush / flush_async / 关窗路径据此等待「已交给后台但还没落盘」的写，
        # 否则 pending 提前清空 + 线程 daemon 化的组合会让退出瞬间静默丢最后一次保存。
        self._save_cond = threading.Condition()
        self._save_inflight = 0

        # 未筛选的普通列表允许单行替换，其他写入仍令所有分桶失效。
        self._cache_epoch = 0
        self._cache_dirty: bool = True
        self._cached_lightweight: Dict[object, List[Dict]] = {}

        # === 异步归档扫描（性能优化）===
        # _archive_meta_cache：file_path → (mtime, info_dict)
        # 后台 _ArchiveScanTask 与同步 get_archived_sessions 两处访问，均以
        # _archive_cache_lock 保护（#41 接入同步缓存复用后语义已变）。
        self._archive_meta_cache: Dict[str, Tuple[float, Dict]] = {}
        self._archive_cache_lock = threading.Lock()
        # 每次发起扫描自增；主线程接收结果时对比 _current_scan_request_id 丢弃过期数据。
        self._current_scan_request_id: int = 0
        # signals 必须在主线程创建（Qt 要求 QObject 的线程亲和性）。
        self._archive_scan_signals = _ArchiveScanSignals()
        self._archive_scan_signals.finished.connect(self._on_archive_scan_finished)
        # 历史首次加载完成信号（后台预热 → 主线程软更新欢迎卡片）
        self._history_load_signals = _HistoryLoadSignals()
        # 当前扫描对应的回调（仅主线程访问，无需锁）。
        self._pending_archive_callback: Optional[Callable[[List[Dict]], None]] = None

        # === 异步归档写盘（IO/序列化转后台线程，防大项目归档卡死 UI）===
        # signals 必须在主线程创建（Qt 要求 QObject 的线程亲和性）。
        self._archive_write_signals = _ArchiveWriteSignals()
        self._archive_write_signals.finished.connect(self._on_archive_write_finished)
        self._archive_task_seq = 0
        self._archive_task_callbacks: dict[int, tuple[Callable, bool]] = {}
        self._archive_task_ids: Dict[int, List[str]] = {}
        self._archive_inflight_ids: set = set()
        self._archive_task_lock = threading.RLock()
        self._session_removal_guards = []
        self._submitting_sessions: dict[str, int] = {}

        # 初始化存储
        self._init_storage()

        # 🛡️ H1（T4-TOP8）：后台线程预热历史会话——启动后提前加载 SQLite 历史，
        # 用户首次打开历史面板时数据已就绪（主线程 0 阻塞）。仅 SQLite 模式生效；
        # 预热失败静默（主路径 _ensure_history_loaded 兜底重试）。
        self._prewarm_history()

    def watch_changes(self, notify):
        """桌面连接共享同一个历史版本。只发送版本号，不在锁内调用远端。"""
        with self._history_lock:
            self._on_change = notify
            return self._cache_epoch, self.writes_message_log

    def _notify_change(self):
        with self._history_lock:
            self._change_queued = False
            callback, version = self._on_change, self._cache_epoch
        if callback is not None:
            try:
                callback(version)
            except (RuntimeError, OSError, PermissionError):
                if self._on_change is callback:
                    self._on_change = None

    def _mark_cache_dirty(self):
        """全部分桶同时失效，阻止较早开始的读请求将旧投影重新放回缓存。"""
        with self._get_history_lock():
            self._cache_epoch += 1
            if self._on_change is not None and not self._change_queued:
                self._change_queued = True
                dispatch.post(self._notify_change)
            self._cache_dirty = True
            self._cached_lightweight.clear()

    def _refresh_cached_session(self, record: Dict, removed_id: str | None, *, moved: bool) -> None:
        """锁内替换普通行。下次读取重算团队，项目分桶和复杂重排整桶失效。"""
        updated = {}
        if not self._cache_dirty and not record.get("team_run_id"):
            for key in (None, ("merge_team", None), _PENDING_PLAIN_ROWS):
                rows = self._cached_lightweight.get(key)
                if rows is None:
                    continue
                if key == ("merge_team", None) and any(row.get("team_merged") for row in rows):
                    # 标题、首问等来自团队服务，不能直接沿用旧聚合行。
                    rows = [row for row in rows if not row.get("team_merged")]
                    key = _PENDING_PLAIN_ROWS
                elif key != _PENDING_PLAIN_ROWS and len(rows) + (removed_id is None) != len(self._history_sessions):
                    continue
                index = 0
                if removed_id is not None:
                    index = next((i for i, row in enumerate(rows) if row.get("session_id") == removed_id), -1)
                    if index < 0:
                        continue
                # 命中读取不等后台写库的结构锁，发布过的列表只读。
                rows = rows.copy()
                if moved:
                    if removed_id is not None:
                        rows.pop(index)
                    # 保存把原记录移到头部，按触发时间稳定降序，同秒新记录排在前面。
                    index = 0
                    stamp = record.get("last_user_ts") or record.get("last_time") or ""
                    if rows:
                        first = rows[0].get("last_user_ts") or rows[0].get("last_time") or ""
                        if not isinstance(stamp, str) or not isinstance(first, str) or stamp < first:
                            continue
                entry = self._to_lightweight_entry(record)
                if moved or removed_id is None:
                    rows.insert(index, entry)
                else:
                    # 改名、标记用户编辑不改变顺序，无需搬移两次后续行。
                    rows[index] = entry
                updated[key] = rows
        self._mark_cache_dirty()
        if updated:
            self._cached_lightweight.update(updated)
            self._cache_dirty = False

    @property
    def _history_sessions(self) -> List[Dict]:
        return self.__dict__["_history_sessions_list"]

    @_history_sessions.setter
    def _history_sessions(self, sessions: List[Dict]):
        # 测试/外部可能整体替换列表；通过 setter 同步维护 session_id → record 索引。
        self.__dict__["_history_sessions_list"] = sessions
        self._sync_session_index()

    def _sync_session_index(self):
        """按当前 _history_sessions 重建 session_id → record 索引（调用方须持 _history_lock）"""
        self._history_by_id = {
            sid: session
            for session in (self.__dict__.get("_history_sessions_list") or [])
            if isinstance(session, dict) and (sid := session.get("session_id"))
        }

    def _get_history_lock(self):
        """用惰性默认锁兼容绕过 __init__ 构造的测试替身"""
        lock = self.__dict__.get("_history_lock")
        if lock is None:
            lock = threading.RLock()
            self.__dict__["_history_lock"] = lock
        return lock

    def _index_remove(self, session_id: Optional[str]):
        """移除已删除会话的索引项（调用方须持 _history_lock）"""
        if session_id:
            self._history_by_id.pop(session_id, None)

    def _trim_history(self) -> list[dict]:
        """在结构锁内限制索引长度。旧引擎尚未领取的保存必须先取得完整副本。"""
        evicted = self._history_sessions[self._history_limit :]
        if evicted:
            for row in evicted:
                sid = row.get("session_id")
                if sid and sid == self._pending_save_session_id:
                    self._do_save()
                self._index_remove(sid)
            del self._history_sessions[self._history_limit :]
        return evicted

    def _deduplicate_history_sessions(self):
        """去重历史会话列表，保持最新的一个

        原实现使用 list.insert(0, ...) 在 reversed 循环里反复前插，是 O(n²)。
        改为基于 dict 保持插入顺序的单次遍历，O(n)。
        列表本身已按 updated_at DESC 排序（最新在索引 0），
        因此正向遍历首次出现的即为最新，保留即可。
        """
        with self._history_lock:
            # 有序字典保留首条。正常无重复时无需再为全部记录构造列表。
            unique_sessions = {}
            for session in self._history_sessions:
                session_id = session.get("session_id")
                if session_id:
                    unique_sessions.setdefault(session_id, session)
            removed = len(self._history_sessions) - len(unique_sessions)
            if removed > 0:
                logger.warning(f"[HistoryManager] 移除了 {removed} 个重复会话")
                self._history_sessions = list(unique_sessions.values())
                self._mark_cache_dirty()
            elif len(self._history_by_id) != len(unique_sessions):
                self._sync_session_index()

    def _init_storage(self):
        """初始化存储层（经 backend 门面获取活跃引擎，行为等价 SessionStore）"""
        use_sqlite = os.environ.get("LLM_SESSION_SQLITE", "1") == "1"

        if use_sqlite:
            try:
                # 函数体内延迟 import：避免与 backend 循环导入
                from ..dependencies import active

                engine = active()
                if history_storage.ready(engine):
                    self._session_store = engine
                    self._use_sqlite = True
                    logger.info("[HistoryManager] 会话存储已启用")

                    # 懒加载：启动时不查 SQLite，首次访问 _history_sessions 时再加载
                    # 避免启动时 SELECT 500 条会话拖慢 UI 首帧
                    return
                else:
                    logger.warning("[HistoryManager] 会话存储未就绪")
            except Exception as e:
                logger.warning(f"[HistoryManager] 会话存储初始化异常: {e}")

    def _snapshot_state(self):
        # 热更新保留已打开的历史管理器，不能依赖新构造函数已执行。
        state = self.__dict__.get("_write_state")
        if state is None:
            state = self.__dict__.setdefault("_write_state", (threading.Lock(), {}, threading.local()))
        return state

    @contextmanager
    def stage_snapshot(self, sid):
        """先登记复制顺序，快照完整入队时才替换旧票据。复制期间不占历史锁。"""
        lock, tickets, _ = self._snapshot_state()
        ticket = object()
        with lock:
            building = self.__dict__.setdefault("_building_snapshots", {})
            candidates = building.setdefault(sid, [])
            candidates.append(ticket)

        def activate():
            with lock:
                if ticket not in candidates:
                    return None
                # 后发先至时，较早的复制即使随后成功，也不能挤掉这份快照。
                del candidates[: candidates.index(ticket) + 1]
                tickets[sid] = ticket
                return ticket

        try:
            yield activate
        finally:
            with lock:
                if ticket in candidates:
                    candidates.remove(ticket)
                if not candidates and building.get(sid) is candidates:
                    del building[sid]

    def reserve_snapshot(self, sid):
        ticket = object()
        lock, tickets, _ = self._snapshot_state()
        with lock:
            self.__dict__.get("_building_snapshots", {}).pop(sid, []).clear()
            tickets[sid] = ticket
        return ticket

    def discard_snapshot(self, sid, ticket):
        """提交入口异常时仅释放自己尚未领取的票据，保留其间新到的写入。"""
        lock, tickets, _ = self._snapshot_state()
        with lock:
            if tickets.get(sid) is ticket:
                tickets.pop(sid, None)

    def _invalidate_snapshot(self, sid, *, frontend_write=False):
        # 保存线程已领取自己的票据，不能作废写盘期间新到的下一份快照。
        lock, tickets, committing = self._snapshot_state()
        if getattr(committing, "sid", None) == sid:
            return
        with lock:
            building = self.__dict__.get("_building_snapshots", {})
            # 旧窗口只看得到已提交的版本，不能连同一次保存取消尚未入库的后台回复。
            if frontend_write and (sid in tickets or building.get(sid)):
                raise OSError("会话正在后台保存，请稍后刷新")
            building.pop(sid, []).clear()
            tickets.pop(sid, None)

    def commit_snapshot(self, sid, ticket, write):
        # 校验和替换同属一次历史操作。后到的完整保存或删除不能被先排队的快照覆盖。
        lock, tickets, committing = self._snapshot_state()
        with self._history_lock:
            with lock:
                if ticket is None or tickets.get(sid) is not ticket:
                    return False
                del tickets[sid]
            previous = getattr(committing, "sid", None)
            committing.sid = sid
            try:
                write()
            finally:
                committing.sid = previous
            return True

    def save_from_frontend(self, name, args, kwargs):
        """旧的历史端口不能隐式截断。显式撤销、删除、清空由会话命令提交。"""
        if name == "update_session_by_id":
            write = self.update_session_by_id
        elif name == "save_session":
            write = self.save_session
        else:
            raise ValueError("未知历史操作")
        self._ensure_history_loaded()
        with self._history_lock:
            return write(*args, **kwargs, _frontend_write=True)

    def _check_frontend_write(self, sid, record):
        # 磁盘上可能只有前半段。先提交同会话的待写内容，失败时保留队列并拒绝覆盖。
        if self.writes_message_log and (sid in self._failed_parts or sid in self._failed_records):
            if not self._commit_pending(sid, report_conflict=True):
                raise OSError("会话还有待重试的写入，请稍后刷新")
        # 列表中的 message_count 是对话轮数。重启后列表可能只有摘要，流式期间内存也可能落后。
        current = self.get_session_by_session_id(sid, cache_messages=False)
        if current is None:
            if sid in self._history_by_id or self.get_session_header(sid, allow_full_read=False) is not None:
                raise OSError("会话正文暂时不可读，无法核对旧窗口的保存请求")
        else:
            previous = current.get("messages") or []
            messages = record["messages"]
            if len(messages) < len(previous):
                raise OSError("拒绝用旧快照截断会话，请刷新后使用显式编辑命令")
            if previous and previous[-1].get("role") == "assistant":
                tail = len(previous) - 1
                pending = previous[-1].get("_partial") and all(
                    msg.get("_interject_pending") is True for msg in messages[tail:]
                )
                if not pending:
                    check_frontend_reply(previous[-1], messages[tail])
        if self.writes_message_log:
            # 片段追加不会递增正文版本。写入事务内还要检查其他进程刚提交的尾部。
            record["_frontend_write"] = True

    def save_session(
        self,
        messages: List[Dict],
        title: str = None,
        session_id: str = None,
        compaction_state: Dict = None,
        compaction_cache: Dict = None,
        system_prompt: str = None,
        project: Optional[str] = None,
        worktree_path: str = None,
        last_api_prompt_tokens: Optional[int] = None,
        last_api_message_count: Optional[int] = None,
        last_api_prompt_from_usage: Optional[bool] = None,
        token_calibration: Optional[float] = None,
        token_calibration_model: Optional[str] = None,
        team_run_id: str = None,
        team_name: str = None,
        agent_name: str = None,
        team_members: str = None,
        pinned: bool = None,
        metadata: Dict = None,
        allow_empty: bool = False,
        user_edited_title: bool = False,
        *,
        _frontend_write: bool = False,
    ) -> bool:
        """保存会话

        Args:
            last_api_prompt_tokens / last_api_message_count /
            last_api_prompt_from_usage / token_calibration / token_calibration_model:
                API 权威上下文占用与自适应校准因子。None（默认）= 保留会话现有值
                ——保存链若不带这些字段绝不能清零，否则历史会话加载后只能退回
                本地估算（与真实值差几倍）。
            team_run_id: 团队运行标识（方案 A 团队会话恢复；非团队会话留空）
                None 表示保留现值（与 update_session 语义对齐）——当会话已
                存在（内存/SQLite）时不覆盖其团队元数据，防止普通编辑把
                团队会话的清空（被 _history_limit 截断出内存的会话无法走
                update 保留路径，save 分支必须兜底）；显式传空串 "" 才清空。
            team_name: 团队名（模板名），None 保留现值
            agent_name: 产出该会话的 agent 角色名，None 保留现值
            team_members: 团队成员快照（JSON 字符串，F3），None 保留现值
            pinned: 置顶标记，None 保留现值
            metadata: 会话级扩展元数据（如模型选择），None 保留现值
            allow_empty: 允许空消息落库——团队成员会话创建时先登记一条记录
                （无对话内容也要出现在历史/可切换/可恢复）；普通保存保持
                `not messages` 早退（防内存释放态空消息覆盖 DB）。
        """
        if session_id and self.is_archiving(session_id):
            return False
        if not messages and not allow_empty:
            return False

        # 保存前先完成 SQLite 懒加载，避免新会话进入待保存队列后，
        # 首次打开历史面板又用数据库快照覆盖内存记录，导致延迟保存找不到目标。
        self._ensure_history_loaded()

        # 保留旧的团队、置顶、用量和模型等字段只需查询一次会话信息，不应为此重新解压消息。
        preserve_pin = pinned is None
        preserve_project = project is None
        existing = (self.get_session_header(session_id) if session_id else None) or {}
        # 只有 None 继承旧值，显式传入空字符串、False 或空字典时允许清空。
        _usage_provided = {
            "last_api_prompt_tokens": last_api_prompt_tokens,
            "last_api_message_count": last_api_message_count,
            "last_api_prompt_from_usage": last_api_prompt_from_usage,
            "token_calibration": token_calibration,
            "token_calibration_model": token_calibration_model,
        }
        session_record = self._build_session_record(
            merge_session_messages(messages),
            title,
            session_id,
            compaction_state=compaction_state,
            compaction_cache=compaction_cache,
            system_prompt=system_prompt,
            project=existing.get("project") if preserve_project else project,
            worktree_path=worktree_path,
            **self._resolve_api_usage_fields(_usage_provided, existing),
            team_run_id=team_run_id if team_run_id is not None else existing.get("team_run_id", ""),
            team_name=team_name if team_name is not None else existing.get("team_name", ""),
            agent_name=agent_name if agent_name is not None else existing.get("agent_name", ""),
            team_members=team_members if team_members is not None else existing.get("team_members", ""),
            pinned=existing.get("pinned", False) if preserve_pin else pinned,
            metadata=metadata if metadata is not None else existing.get("metadata"),
            context_usage_hint=existing.get("context_usage", 0),
        )
        session_record["user_edited_title"] = bool(user_edited_title)
        if existing.get("user_edited_title"):
            session_record["user_edited_title"] = True
            session_record["title"] = existing["title"]
        new_session_id = session_record["session_id"]

        # 更新内存缓存（结构锁内完成查找+替换，防并发插入导致误删他条记录）
        with self._history_lock:
            if _frontend_write and session_id:
                self._check_frontend_write(new_session_id, session_record)
            self._invalidate_snapshot(new_session_id, frontend_write=_frontend_write)
            if self.writes_message_log:
                session_record["_inherit_columns"] = [
                    key for key, keep in (("pinned", preserve_pin), ("project", preserve_project)) if keep
                ]
            existing_index = self.find_index_by_session_id(new_session_id)

            current = None
            if existing_index is not None:
                current = self._history_sessions[existing_index]
                if current.get("user_edited_title"):
                    session_record.update(title=current["title"], user_edited_title=True)
                if preserve_pin:
                    session_record["pinned"] = bool(current.get("pinned"))
                if preserve_project:
                    session_record["project"] = current.get("project") or "默认项目"
                # 更新现有会话时，移动到列表开头以保持与 SQLite ORDER BY updated_at DESC 一致
                self._history_sessions.pop(existing_index)
            self._history_sessions.insert(0, session_record)
            self._history_by_id[new_session_id] = session_record
            evicted = self._trim_history()
            if len(evicted) + (existing_index is not None) > 1:
                # 历史上限缩小可能一次淘汰多条，无法用一次行替换表达。
                self._mark_cache_dirty()
            else:
                removed_id = new_session_id if existing_index is not None else None
                if evicted:
                    removed_id = evicted[0].get("session_id")
                self._refresh_cached_session(session_record, removed_id, moved=True)
            # 日志引擎在同一结构锁内比较前后正文，不能让后来的保存改变保留片段的判据。
            if self.writes_message_log:
                self._persist_session(session_record, previous=current or existing)
            else:
                # 索引发布到防抖登记之间，不能让回收线程清空尚未领取的正文。
                self._persist_session(session_record)
        return True

    def _persist_session(self, session_record: Dict, *, previous=None):
        """日志引擎立即提交，其他插件沿用原保存调度。"""
        if self._use_sqlite and self._session_store:
            self._schedule_save(session_record.get("session_id"), previous=previous)

    def _resolve_api_usage_fields(self, provided: Dict, existing: Optional[Dict]) -> Dict:
        """合并 API 用量字段：调用方未提供的（None）沿用会话现有值。

        与 team_* 同范式：保存路径（尤其高频 update_session）不带这些字段时
        必须保留现值，否则每保存一次就把 API 权威值清零（旧实现正是如此，
        导致历史会话永远走本地重算）。
        """
        resolved = {}
        for key in _API_USAGE_FIELDS:
            value = provided.get(key, None)
            if value is None and existing:
                value = existing.get(key, None)
            if key == "last_api_prompt_tokens" or key == "last_api_message_count":
                resolved[key] = int(value or 0)
            elif key == "token_calibration":
                try:
                    resolved[key] = float(value or 0)
                except (TypeError, ValueError):
                    resolved[key] = 0.0
            elif key == "token_calibration_model":
                resolved[key] = str(value or "")
            else:
                # last_api_prompt_from_usage：三态（True/False/None）
                resolved[key] = None if value is None else bool(value)
        return resolved

    def build_export_record(self, **kwargs):
        return self._build_session_record(**kwargs)

    def frontend_export_record(self, snapshot: dict) -> dict:
        """Produce the archive-compatible share record in storage authority.

        The caller supplies its live projection so an unsaved streaming tail cannot
        be replaced with older persisted data. Never modify storage in this path.
        """
        sid = str(snapshot.get("session_id") or "")
        live = snapshot.get("messages") or []
        messages = []
        if sid:
            try:
                from ..dependencies import active

                read = getattr(active(), "get_full_messages", None)
                persisted = (read(sid) or []) if callable(read) else []
                if len(persisted) >= len(live):
                    messages = engine_messages.consolidate_messages(persisted)
            except Exception:
                logger.warning("[Share] 全量消息读取失败，回退内存消息", exc_info=True)
        messages = messages or engine_messages.consolidate_messages(live)
        if not messages:
            return {}
        return self.build_export_record(
            merged_messages=messages,
            title=snapshot.get("title") or "",
            session_id=sid,
            compaction_state=snapshot.get("compaction_state"),
            compaction_cache=snapshot.get("compaction_cache"),
            system_prompt=snapshot.get("system_prompt") or "",
            project=snapshot.get("project") or "默认项目",
            worktree_path=snapshot.get("worktree_path") or "",
        )

    def _build_session_record(
        self,
        merged_messages: List[Dict],
        title: str = None,
        session_id: str = None,
        compaction_state: Dict = None,
        compaction_cache: Dict = None,
        system_prompt: str = None,
        project: Optional[str] = None,
        worktree_path: str = None,
        last_api_prompt_tokens: Optional[int] = None,
        last_api_message_count: Optional[int] = None,
        last_api_prompt_from_usage: Optional[bool] = None,
        token_calibration: Optional[float] = None,
        token_calibration_model: Optional[str] = None,
        team_run_id: str = "",
        team_name: str = "",
        agent_name: str = "",
        team_members: str = "",
        pinned: bool = False,
        metadata: Optional[Dict] = None,
        context_usage_hint: Optional[int] = None,
    ) -> Dict:
        now = datetime.now()
        saved_at = now.strftime("%Y-%m-%d %H:%M:%S")
        session_id = session_id or uuid.uuid4().hex[:8]

        merged_messages = self._ensure_message_timestamps(merged_messages, saved_at)
        last_msg_time = self._extract_last_message_time(merged_messages)
        if not title:
            for msg in merged_messages:
                if msg.get("role") == "user" and not msg.get("_hook_event"):
                    # R3 风格防御：跳过未打标的任务邮件注入路径（旧数据无
                    # _hook_event 的 "📨 **来自 [...] 的任务邮件：**" 文本），
                    # 与 get_team_first_question 的防御对齐，title 不被邮件污染。
                    if str(msg.get("content", "")).startswith("📨 **来自"):
                        continue
                    content = msg.get("content", "")
                    if isinstance(content, list):
                        content = engine_messages.content_to_text(content)
                    title = content[:30].strip() or "新对话"
                    break
            else:
                title = "新对话"

        _pair_count = self._count_conversation_pairs(merged_messages)
        _preview = extract_message_preview(merged_messages)
        # 🛡️ 流式中途落盘的 partial 尾巴：跳过全量 token 估算。
        # 这条是半截回复（main_widget._maybe_flush_partial_reply 每 25s 覆盖一次），
        # context_usage 只是它的中间值，正常结束会被完整消息整体替换并重算。
        # 每 25s 为半截内容全量遍历一次消息列表纯属浪费（800 轮会话实测 0.45ms）。
        # 用上一版记录值占位：局部更新，不会让占用显示在两次落盘之间来回跳。
        _tail_partial = bool(merged_messages) and bool(merged_messages[-1].get("_partial"))
        if _tail_partial:
            _ctx_tokens = int(context_usage_hint or 0)
        else:
            _ctx_tokens = base_tokens.count_messages_tokens(merged_messages)
        return {
            "session_id": session_id,
            "saved_at": saved_at,
            "title": title,
            "project": project or "默认项目",
            "last_time": last_msg_time,
            "last_user_ts": extract_last_user_ts(merged_messages),
            "messages": merged_messages,
            "message_count": _pair_count,
            "preview": _preview,
            "compaction_state": dict(compaction_state or {}),
            "compaction_cache": dict(compaction_cache or {}),
            "system_prompt": system_prompt or "",
            "user_edited_title": False,
            "worktree_path": worktree_path or "",
            "context_usage": _ctx_tokens,
            "last_api_prompt_tokens": last_api_prompt_tokens if last_api_prompt_tokens is not None else 0,
            "last_api_message_count": last_api_message_count if last_api_message_count is not None else 0,
            # None → 保持 None（未知），不能落成 False
            "last_api_prompt_from_usage": last_api_prompt_from_usage,
            "token_calibration": token_calibration if token_calibration is not None else 0.0,
            "token_calibration_model": token_calibration_model or "",
            # 团队元数据（方案 A 团队会话恢复基础；非团队会话保持空串）
            "team_run_id": team_run_id or "",
            "team_name": team_name or "",
            "agent_name": agent_name or "",
            # 团队成员快照（F3：JSON 字符串，恢复时找回无会话记录的手动成员）
            "team_members": team_members or "",
            # 会话置顶标记（历史面板置顶分组；新会话默认未置顶）
            "pinned": bool(pinned),
            # 会话级扩展元数据（模型选择等，随会话持久化）
            "metadata": dict(metadata or {}),
        }

    def get_current_title(self, index: int) -> str:
        with self._history_lock:
            if 0 <= index < len(self._history_sessions):
                return self._history_sessions[index].get("title", "")
        return ""

    @contextmanager
    def _edit_header(self, sid):
        """旧存储可能还有一份整条写入，轻量编辑要在该次写入之前或之后完整生效。"""
        with self._history_lock:
            queued = self._whole_writes.get(sid)
            if queued is None:
                yield
                return
            with self._save_write_lock:
                yield
                if current := self._history_by_id.get(sid):
                    for key in ("title", "user_edited_title", "pinned"):
                        if key in current:
                            queued[key] = current[key]

    def rename_session(self, session_id: str, title: str, *, manual=True) -> bool:
        """标题和用户编辑标志一次提交。延迟的自动标题不能覆盖用户编辑。"""
        title = title.strip()
        if not session_id or not title or self.is_archiving(session_id):
            return False
        self._ensure_history_loaded()
        with self._edit_header(session_id):
            record = self._history_by_id.get(session_id)
            if record is None:
                if not self._use_sqlite:
                    return False
                record = self.get_session_header(session_id, allow_full_read=False)
            if not record or (not manual and record.get("user_edited_title")):
                return False
            if self._use_sqlite:
                change = getattr(self._session_store, "rename_session", None)
                if change:
                    if not change(session_id, title, manual=manual):
                        return False
                elif update := getattr(self._session_store, "update_session_title", None):
                    if not update(session_id, title):
                        return False
                elif not history_storage.edit(
                    self._session_store,
                    session_id,
                    self._pending_body(session_id),
                    title=title,
                    user_edited_title=manual or bool(record.get("user_edited_title")),
                ):
                    return False
            record["title"] = title
            if manual:
                record["user_edited_title"] = True
            if pending := self._failed_records.get(session_id):
                pending.update(title=title, user_edited_title=bool(record.get("user_edited_title")))
            self._refresh_cached_session(record, session_id, moved=False)
        self._refresh_db_signature()
        return True

    def update_session_title_by_id(self, session_id: str, new_title: str) -> bool:
        """按 session_id 更新标题（锁内定位，避免并发插入导致 index 错位）。"""
        if not session_id:
            return False
        with self._history_lock:
            session = self._history_by_id.get(session_id)
            if session is not None:
                session["title"] = new_title
                self._refresh_cached_session(session, session_id, moved=False)
                return True
        return False

    def set_user_edited_title_by_id(self, session_id: str, edited: bool = True) -> bool:
        """按 session_id 标记标题已被用户编辑"""
        if not session_id:
            return False
        with self._history_lock:
            session = self._history_by_id.get(session_id)
            if session is not None:
                session["user_edited_title"] = edited
                self._refresh_cached_session(session, session_id, moved=False)
                return True
        return False

    def update_session_title(self, index: int, new_title: str):
        """index 兼容入口：先取 session_id 再按 id 定位（index 可能在并发插入后错位）。"""
        with self._history_lock:
            if not (0 <= index < len(self._history_sessions)):
                return
            session_id = self._history_sessions[index].get("session_id")
        self.update_session_title_by_id(session_id, new_title)

    def set_user_edited_title(self, index: int, edited: bool = True):
        """index 兼容入口：先取 session_id 再按 id 定位。"""
        with self._history_lock:
            if not (0 <= index < len(self._history_sessions)):
                return
            session_id = self._history_sessions[index].get("session_id")
        self.set_user_edited_title_by_id(session_id, edited)


    def update_topic_summary(self, index: int, summary: str):
        self.update_session_title(index, summary)

    def get_topic_summary(self, index: int) -> str:
        return self.get_current_title(index)


    def _count_conversation_pairs(self, messages: List[Dict]) -> int:
        return sum(map(engine_messages.counts_as_session_input, messages))

    def _read_history_index(self, signature: tuple | None) -> bool:
        """调用方持加载锁。查询期间有保存完成时，也不能用先前读取的列表替换这条会话。"""
        with self._get_history_lock():
            epoch = self._cache_epoch
            waiting = self._failed_records.keys() | self._whole_writes.keys()
            if self._pending_save_session_id:
                waiting.add(self._pending_save_session_id)

        sessions = history_storage.lightweight(self._session_store, self._history_limit)
        if sessions is None:
            logger.warning("[HistoryManager] 历史列表读取失败，保留现有记录供下次重试")
            return False
        with self._get_history_lock():
            if self._cache_epoch != epoch:
                return False
            if waiting:
                pending = [row for row in self._history_sessions if row.get("session_id") in waiting]
                ids = {row["session_id"] for row in pending}
                sessions = (pending + [row for row in sessions if row.get("session_id") not in ids])[
                    : self._history_limit
                ]
            self._history_sessions = sessions
            self._deduplicate_history_sessions()
            self._history_loaded = True
            # 只确认查询开始前的版本。另一连接在查询返回后提交的变更还需下次刷新。
            self._db_signature_stored = signature
            self._mark_cache_dirty()
        return True

    def _ensure_history_loaded(self) -> bool:
        """懒加载历史会话数据（首次访问时从 SQLite 加载）

        🛡️ H1（T4-TOP8）：持 _history_load_lock 保护"检查-加载"原子性——
        后台预热线程（_prewarm_history）与主线程首次访问可能并发进入：
        - 预热进行中：主线程等待锁（至多=查询耗时，与原同步方案等价，
          不劣化；预热把耗时从"用户操作时"提前到"启动后台"）
        - 预热失败：_history_loaded 不置 True，主线程首次访问兜底重试
          （与原惰性加载行为一致，功能不降级）
        - 二次检查 + 条件赋值：SQLite 查询完成后再次检查 _history_loaded，
          且赋值前条件判断（GIL 原子）——查询/检查期间外部（测试注入/
          主线程抢先）已置 True 或写入 _history_sessions 时以外部为准，
          不覆盖（消除 H1-R3 极端竞态窗口）

        Returns:
            True=已加载（含早已加载）；False=本次未能加载（查询失败/异常），
            调用方可据此重试（预热线程用）。
        """
        if not self._use_sqlite:
            return False
        # 已加载的保存路径可能正持有历史锁。列表刷新先取加载锁再取历史锁，不能反向等待。
        if self._history_loaded:
            return True
        loaded_now = False
        with self._history_load_lock:
            if self._history_loaded:
                return True
            try:
                loaded_now = self._read_history_index(self._db_signature())
            except Exception as e:
                logger.warning(f"[HistoryManager] 懒加载历史会话异常: {e}")
        # 锁外发信号：接收方（主线程槽）可能回头查历史缓存，避免持锁重入。
        # 跨线程 emit 自动走 queued（信号对象在主线程创建）。
        # 用于欢迎卡片等「首屏走快速路径、预热完成后软更新」的场景。
        if loaded_now:
            try:
                self._history_load_signals.loaded.emit()
            except Exception:
                pass
        return loaded_now

    def _prewarm_history(self):
        """后台线程预热历史会话（T4-TOP8）：首次历史加载从主线程移到后台

        应用启动后（HistoryManager 构造完成）延迟 1s 启动后台线程执行
        _ensure_history_loaded，用户首次打开历史面板时数据已就绪，主线程
        首开历史面板 0 阻塞（预热完成后）。

        🛡️ H1-R2（devil-advocate 挑刺）：延迟 1s 而非构造后立即预热——
        避免与窗口首帧创建/布局争 IO/CPU（用户不可能在启动后 1s 内打开
        历史面板，延迟对目标零影响，消除启动首帧争抢）。
        用 threading.Timer 而非 QTimer.singleShot：回调在 timer 线程执行
        （真正的后台线程），主线程不阻塞；且不依赖 Qt 事件循环。

        🛡️ H1-R3：延迟 1s 同时消除测试注入竞态——测试构造后立即注入
        _history_loaded=True 必然早于预热启动，预热查询后二次检查命中
        直接返回，不覆盖注入数据。

        线程安全论证：
        - db_manager 读路径线程安全（P4 已确认）：WAL + 读写锁分离 +
          check_same_thread=False，SELECT 走共享读锁，可与写路径并发
        - 本线程仅调用 _ensure_history_loaded，由 _history_load_lock 与
          主线程首次访问串行化（不会双重加载/半初始化）
        - 预热失败静默：_history_loaded 不置 True，主路径兜底重试（硬约束：
          预热不能改变"用户访问时数据正确"的保证）
        - daemon 线程：退出时不等待；被杀时赋值单条原子（无半状态）、
          _history_loaded 未置 True（主路径兜底）
        """
        if not self._use_sqlite:
            return

        def _do_prewarm(attempt: int = 0):
            try:
                if self._ensure_history_loaded():
                    return
                # 预热窗口期查询失败（如启动瞬时 disk I/O error）：延迟重试，
                # 避免用户首开历史面板撞上空列表；至多 2 次，运行期读取路径
                # （get_history_list）天然继续兜底重试
                if attempt < 2:
                    retry = threading.Timer(5.0, lambda: _do_prewarm(attempt + 1))
                    retry.daemon = True
                    retry.start()
            except Exception as e:
                logger.warning(f"[HistoryManager] 历史预热异常: {e}")

        # threading.Timer 不支持 name/daemon 参数：用 Thread 包装实现
        # 延迟 1s + daemon（应用退出不等待）
        def _delayed_start():
            try:
                time.sleep(1.0)
                _do_prewarm()
            except Exception:
                pass

        threading.Thread(target=_delayed_start, daemon=True, name="history-prewarm").start()

    def _db_signature(self) -> Optional[tuple]:
        """优先使用引擎变更标志，旧引擎仍按数据库和 WAL 的修改时间检测。"""
        if not self._use_sqlite or self._session_store is None:
            return None
        if isinstance(self._session_store, SessionChangeCapability):
            try:
                token = self._session_store.session_change_token()
                if isinstance(token, tuple):
                    return token
            except Exception as exc:
                logger.debug(f"会话变更检测降级: {exc}")
        db_path = getattr(self._session_store, "_db_path", None)
        if not db_path:
            return None
        try:
            sig = [os.path.getmtime(db_path)]
            wal_path = db_path + "-wal"
            if os.path.exists(wal_path):
                sig.append(os.path.getmtime(wal_path))
            return tuple(sig)
        except OSError:
            return None

    def _reload_if_db_changed(self):
        """跨进程一致性：检测 SQLite 被其他 OS 进程修改后，把本进程内存缓存与
        SQLite 重新对齐，避免各窗口的历史卡片/欢迎卡片互相陈旧、且重开也无法刷新。

        [PERF] 读路径不得同步写盘。旧实现在签名变化时无条件 ``self.flush()``
        （内部 ``_do_save(synchronous=True)``：全量 serialize+zstd+写盘，大会话
        实测 500ms+），而签名变化最常见的来源就是**本进程自己刚写完**——
        流式结束 → _save_current_session_to_history 置脏 → _notify_history_data_changed
        → get_history_list → 本方法，每次对话完都白付一次同步全量写盘。
        2026-10-31 运行日志里 MainThreadWatchdog 抓到 4 次（最长 544ms）。

        改成：本进程有待保存会话时，内存就是最新权威数据。把写丢给后台线程，
        本次**不重载**（重载会把内存换成 SQLite 旧快照，反而丢数据），签名也
        不推进，下次读取时再对齐（后台写完成时会 ``_refresh_db_signature``）。
        仅应在读取路径（get_history_list 等）调用，不破坏写入路径的权威状态。
        """
        if not self._use_sqlite or self._session_store is None:
            return
        sig = self._db_signature()
        if sig is None:
            return
        if self._db_signature_stored is not None and sig == self._db_signature_stored:
            return  # 未变化，跳过（含本进程自身写入后已对齐的情况）

        if self._pending_save_session_id:
            # 本进程有未落盘的写：内存领先于 SQLite，重载会回退。后台写盘后再对齐。
            logger.debug(
                f"[HistoryManager] 有待保存会话，跳过跨进程重载并异步写盘: "
                f"{self._pending_save_session_id[:8]}..."
            )
            try:
                self.flush_async()
            except Exception:
                logger.exception("[HistoryManager] 跨进程重载前 flush_async 失败")
            return

        with self._history_load_lock:
            try:
                self._read_history_index(sig)
            except Exception as e:
                logger.warning(f"[HistoryManager] 跨进程重载失败: {e}")

    def get_recent_lightweight(self, limit: int = 300, project: Optional[str] = None) -> List[Dict]:
        """首屏快速路径：不等全量历史加载，直接按 SQL LIMIT 取最近 N 条轻量会话。

        欢迎卡片首屏只需要「最近 6 条 + 消息数前 6 条」，而 _ensure_history_loaded
        要读 5000 条（慢盘实测 500ms+ 主线程阻塞）。本方法走 SQL LIMIT + 项目
        过滤，实测 0.1ms（N=6）~20ms（N=300），用于预热未完成的窗口期出首屏；
        预热完成后由 _history_load_signals.loaded 通知主线程软更新为全量口径。

        返回按 updated_at 降序，字段口径与 get_history_list 的轻量条目一致
        （直接来自 _row_to_session_lightweight），不走内存缓存与去重。
        """
        if not self._use_sqlite or self._session_store is None:
            return []
        try:
            rows = history_storage.lightweight(self._session_store, limit, project)
            return rows if rows is not None else []
        except Exception as e:
            logger.warning(f"[HistoryManager] 快速取最近会话失败: {e}")
            return []

    def frontend_session_references(self, limit=2000):
        from ..dependencies import active

        return frontend_reference_rows(active(), limit)

    def frontend_history_page(self, project="", search="", offset=0, limit=30):
        """Bounded public history projection, executed only by storage authority."""
        offset = max(0, int(offset))
        limit = min(120, max(1, int(limit)))
        needle = str(search or "").strip().casefold()
        rows = [r for r in self.get_history_list(project or None)
                if isinstance(r, dict) and r.get("session_id")
                and needle in str(r.get("title") or r.get("name") or "").casefold()]
        page = rows[offset:offset + limit]
        return {
            "sessions": [{
                "session_id": str(r["session_id"]),
                "title": str(r.get("title") or r.get("name") or ""),
                "updated_at": r.get("updated_at") or r.get("last_time") or r.get("timestamp") or "",
                "project": str(r.get("project") or ""),
            } for r in page],
            "more": offset + len(page) < len(rows),
        }

    def frontend_project_map(self, session_ids):
        ids = set(session_ids)
        return {r["session_id"]: str(r.get("project") or "")
                for r in self.get_history_list()
                if isinstance(r, dict) and r.get("session_id") in ids}

    def frontend_project_directory(self, names=None):
        """Batch directory: project metadata and durable workdir, no UI cache."""
        from ..dependencies import active

        storage = active()
        counts = storage.get_session_counts()
        workdirs = getattr(storage, "project_workdir", None)
        paths = workdirs.list_all() if workdirs is not None else {}
        names = list(self.get_project_list()) if names is None else list(names)
        return {
            name: {"sessions": counts.get(name, 0), "worktrees": int(bool(paths.get(name))),
                   "root_dir": paths.get(name) or ""}
            for name in names
        }

    def get_history_list(
        self,
        project: Optional[str] = None,
        with_messages: bool = False,
        merge_team: bool = False,
        sync_db: bool = True,
    ) -> List[Dict]:
        """获取历史会话列表，可选按项目过滤，按最后对话时间排序

        Args:
            project: 项目名过滤
            with_messages: 是否包含完整消息数组（为 False 时返回轻量列表）
            merge_team: 为 True 时，team_run_id 非空的会话按 run_id 聚合为
                单个合并条目（团队成员不再逐条出现），普通会话条目保持不变。
                仅在 with_messages=False（轻量列表）时生效。
            sync_db: 为 False 时跳过跨进程重载探测（_reload_if_db_changed），
                直接信任本进程内存。仅供「本进程刚写入、内存即权威」的高频
                读取热路径使用（欢迎卡每轮收尾刷新）——db signature 每轮保存
                后必然变化，探测会在主线程触发全量 SQLite 重载 + WAL 锁等待
                （watchdog 实测 500ms+）。跨进程变更由低频读取方（历史面板等
                sync_db=True 调用）兜底刷新，欢迎卡只损失展示时效性。
        """
        self._ensure_history_loaded()
        # 跨进程一致性：若其他 OS 进程已提交（WAL 模式写入 -wal），重载本进程内存缓存
        if sync_db:
            self._reload_if_db_changed()

        cache_key = ("merge_team", project) if merge_team else project
        if not with_messages and not self._cache_dirty:
            cached = self._cached_lightweight.get(cache_key)
            if cached is not None:
                return list(cached)

        with self._get_history_lock():
            if self._cache_dirty:
                self._cached_lightweight.clear()
            ordinary = None
            if merge_team and project is None and not with_messages:
                ordinary = self._cached_lightweight.get(_PENDING_PLAIN_ROWS)
            if ordinary is None or len(self._history_by_id) != len(self._history_sessions):
                self._deduplicate_history_sessions()
                ordinary = None
            sessions = self._history_sessions.copy()
            epoch = self._cache_epoch

        # 团队聚合可能读取其他服务和数据库，不在结构锁内执行。
        if ordinary is not None:
            sessions = [s for s in sessions if (s.get("team_run_id") or "").strip()]
        elif project:
            sessions = [s for s in sessions if s.get("project", "默认项目") == project]
        sessions.sort(key=lambda x: x.get("last_user_ts") or x.get("last_time") or "", reverse=True)
        if with_messages:
            return sessions
        if merge_team:
            result = self._merge_team_lightweight(sessions, ordinary=ordinary)
        else:
            result = [self._to_lightweight_entry(s) for s in sessions]
        with self._history_lock:
            # 后台保存可能在构建期间更新了索引，旧投影不能覆盖新一代缓存。
            if epoch == self._cache_epoch:
                if ordinary is not None:
                    self._cached_lightweight.pop(_PENDING_PLAIN_ROWS, None)
                # 限制不存在的项目名产生的负缓存，保留常用空项目的快速读取。
                if result or not project or len(self._cached_lightweight) < 64:
                    self._cached_lightweight[cache_key] = list(result)
                self._cache_dirty = False
        return result

    def _to_lightweight_entry(self, s: Dict) -> Dict:
        """构建单个会话的轻量列表条目（get_history_list 轻量模式共用）。

        普通会话与团队合并条目共用同一字段结构，保证 UI 层字段访问一致。
        """
        preview = s.get("preview")
        if not preview:
            preview = extract_message_preview(s.get("messages", []), 50)
        return {
            "session_id": s.get("session_id", ""),
            "saved_at": s.get("saved_at", ""),
            "title": s.get("title", ""),
            "project": s.get("project", "默认项目"),
            "last_user_ts": s.get("last_user_ts", "") or "",
            "last_time": s.get("last_time", ""),
            "message_count": s.get("message_count", 0),
            "preview": preview,
            "user_edited_title": s.get("user_edited_title", False),
            "worktree_path": s.get("worktree_path", "") or "",
            # 团队元数据（方案 A 团队会话恢复基础；非团队会话为空串）
            "team_run_id": s.get("team_run_id", "") or "",
            "team_name": s.get("team_name", "") or "",
            "agent_name": s.get("agent_name", "") or "",
            # 团队成员快照（F3：JSON 字符串，透传）
            "team_members": s.get("team_members", "") or "",
            # 会话置顶标记（历史面板置顶分组）
            "pinned": bool(s.get("pinned", False)),
        }

    def _merge_team_lightweight(self, sessions: List[Dict], *, ordinary: list[Dict] | None = None) -> List[Dict]:
        """构建合并团队会话后的轻量列表（merge_team=True 路径）。

        规则：
        - team_run_id 非空的会话按 run_id 聚合为单个合并条目
        - 合并条目字段：team_run_id / team_name / agent_names（成员列表）/
          member_count / team_merged=True / session_id=组内 last_time 最新会话 /
          last_time=组内最新 / title=团队任务名（run 级共享标题，未生成时回退团队名）/
          preview=团队首问（get_team_first_question）/
          members=成员轻量记录列表（供 UI 展开成员列表 / 单独进入成员会话）
        - 组内成员会话不再逐条出现；普通会话条目保持不变
        - 整体仍按 last_time 降序排序
        """
        # 普通行始终先于团队组加入稳定排序，时间相同时保持原先的次序。
        result: List[Dict] = ordinary.copy() if ordinary is not None else []
        # 聚合 key = (run_id, project)：同 run_id 跨 project 的会话按项目拆分为
        # 独立合并条目（Bug A 兜底），避免不同项目下团队条目成员/会话互相污染。
        team_groups: Dict[Tuple[str, str], Dict] = {}  # (run_id, project) -> 合并条目
        team_task_titles: Dict[str, str] = {}  # run_id -> 团队任务名（run 级共享标题）

        for s in sessions:
            run_id = (s.get("team_run_id") or "").strip()
            if not run_id:
                result.append(self._to_lightweight_entry(s))
                continue
            # project 归一化：与 _to_lightweight_entry 默认值保持一致
            project = (s.get("project") or "默认项目").strip()

            group = team_groups.get((run_id, project))
            if group is None:
                if run_id not in team_task_titles:
                    task_title = ""
                    try:
                        from ..dependencies import teams

                        task_title = (teams().get_team_title_for_run_id(run_id) or "").strip()
                    except Exception:
                        task_title = ""
                    team_task_titles[run_id] = task_title
                group = {
                    "team_run_id": run_id,
                    "team_name": (s.get("team_name") or "").strip(),
                    "agent_names": {},
                    "_member_index": {},
                    "_snapshots": set(),
                    "_snapshot_members": {},
                    "member_count": 0,
                    "team_merged": True,
                    "session_id": s.get("session_id", ""),
                    "saved_at": s.get("saved_at", ""),
                    "title": team_task_titles.get(run_id) or (s.get("team_name") or "").strip() or s.get("title", ""),
                    "project": s.get("project", "默认项目"),
                    "last_user_ts": s.get("last_user_ts", "") or "",
                    "last_time": s.get("last_time", ""),
                    "message_count": 0,
                    "preview": "",
                    "user_edited_title": False,
                    "worktree_path": s.get("worktree_path", "") or "",
                    "agent_name": "",
                    "members": [],
                }
                team_groups[(run_id, project)] = group

            agent = (s.get("agent_name") or "").strip()
            if agent:
                group["agent_names"][agent] = None
            # 以首次出现的位置展示，同一角色只更新到最新会话。成员键沿用未去空白的原值。
            member_agent = s.get("agent_name") or ""
            members = group["members"]
            index = group["_member_index"].get(member_agent)
            if index is None:
                group["_member_index"][member_agent] = len(members)
                members.append(self._to_lightweight_entry(s))
            elif (s.get("last_time") or "") >= (members[index].get("last_time") or ""):
                members[index] = self._to_lightweight_entry(s)
            # 组内 last_time 最新会话 → 同步 session_id / last_time / saved_at / worktree_path
            if (s.get("last_time") or "") >= (group.get("last_time") or ""):
                group["session_id"] = s.get("session_id", "")
                group["last_time"] = s.get("last_time", "")
                group["saved_at"] = s.get("saved_at", "")
                group["worktree_path"] = s.get("worktree_path", "") or ""
            if (s.get("last_user_ts") or "") > (group.get("last_user_ts") or ""):
                group["last_user_ts"] = s.get("last_user_ts", "")
            group["message_count"] += s.get("message_count", 0) or 0
            # 🛡️ F3（T2-P3 第 1/2 层）：合并条目收集成员会话的 team_members 快照
            # （JSON 字符串：手动加入但无会话记录的成员），最后并入成员列表——
            # 手动成员在历史合并条目中可见（不依赖当前 team.json，历史 run 的
            # team.json 会被新 run 覆盖，快照随会话落库根治）。
            # T3：改用 parse_team_members_snapshot 收集含 window_id 的记录——
            # 同角色多成员（两个 build 异 wid）各保留一条，不再按 agent 名覆盖。
            snap = (s.get("team_members") or "").strip()
            # 同一轮的各成员通常保存相同快照。仅本次聚合内复用，跨版本仍按首次出现顺序合并。
            if snap and snap not in group["_snapshots"]:
                group["_snapshots"].add(snap)
                for rec in parse_team_members_snapshot(snap):
                    # 历史列表按角色和窗口展示，同一窗口切换模型后仍是同一个成员。
                    group["_snapshot_members"][rec["agent_name"], rec["window_id"]] = None

        # 快照可能早于成员离队。已存在的会话记录优先于快照，避免已脱队的
        # 普通历史作为无会话的幽灵成员重新出现在团队分组中。
        record_runs = {
            s["session_id"]: str(s.get("team_run_id") or "")
            for rows in (sessions, ordinary or ()) for s in rows if s.get("session_id")
        } if team_groups else {}
        # 为每个团队组填充 preview（团队首问，仍按 run_id 查，跨 project 组共享）
        for (run_id, _project), group in team_groups.items():
            group["preview"] = self.get_team_first_question(run_id)
            # 🛡️ F3/T3：快照成员并入成员列表。
            # 1) 有 window_id 的记录（T3 新格式）：同 agent 多成员各保留一条——
            #    若 members 已有同 agent 无 wid 的会话行则补上 wid；否则追加
            #    独立成员行（无会话记录 → session_id=""，UI 空窗口语义）。
            # 2) 无 wid 老格式（纯名字快照）：仍走 agent_names 去重补充（兼容
            #    老数据）；同时若 members 无同 agent 行则追加成员行，保证
            #    member_count 与展开区行数一致（F3 手动成员可见）。
            # member_count 语义 = 成员数：同角色异 wid 各算 1（T3 决策）。
            del group["_snapshots"]
            snap_members = group.pop("_snapshot_members")
            unbound = group.pop("_member_index")
            # 先绑定窗口，再补仅有角色名的旧格式，避免同一人显示两次。
            for with_window in (True, False):
                for name, window_id in snap_members:
                    if bool(window_id) != with_window or (not window_id and name in group["agent_names"]):
                        continue
                    if window_id:
                        if window_id not in record_runs:
                            header = self.get_session_header(window_id, allow_full_read=False)
                            record_runs[window_id] = (
                                str(header.get("team_run_id") or "") if header else None
                            )
                        if record_runs[window_id] is not None and record_runs[window_id] != run_id:
                            continue
                    group["agent_names"][name] = None
                    index = unbound.pop(name, None)
                    if index is not None:
                        group["members"][index]["window_id"] = window_id
                    else:
                        group["members"].append(
                            {
                                "agent_name": name,
                                "window_id": window_id,
                                "session_id": "",
                                "title": "",
                                "last_time": "",
                                "saved_at": "",
                                "team_run_id": run_id,
                            }
                        )
            group["agent_names"] = list(group["agent_names"])
            group["member_count"] = len(group["members"])
            result.append(group)

        # 整体按最后用户触发对话时间降序（合并条目参与排序）
        result.sort(key=lambda x: x.get("last_user_ts") or x.get("last_time") or "", reverse=True)
        return result

    def get_projects(self) -> List[str]:
        """获取所有不重复的项目名"""
        if self._use_sqlite and self._session_store:
            return self._session_store.get_projects()
        projects = set()
        for s in self._history_sessions:
            p = s.get("project", "默认项目")
            if p and not p.startswith("__archived__/"):
                projects.add(p)
        if not projects:
            return ["默认项目"]
        return sorted(projects)

    def move_to_project_by_id(self, session_id: str, project: str) -> bool:
        """按 session_id 将会话移动到指定项目（避免调用方先查 index 再写入的竞态）。"""
        if not session_id:
            return False
        self._ensure_history_loaded()
        with self._history_lock:
            if session_id not in self._history_by_id:
                return False

        if self._use_sqlite and self._session_store:
            # A queued or in-flight full snapshot can contain the previous project
            # value. Drain it before the narrow project-column update so it cannot
            # overwrite the move after the UI reports success.
            self.flush()
            if not self._wait_inflight_saves():
                return False

        with self._history_lock:
            target = self._history_by_id.get(session_id)
            if target is None:
                return False
            if self._use_sqlite and self._session_store:
                update = getattr(self._session_store, "update_session_project", None)
                if update:
                    if not update(session_id, project):
                        return False
                elif not history_storage.edit(
                    self._session_store, session_id, self._pending_body(session_id), project=project
                ):
                    return False
            target["project"] = project
            if pending := self._failed_records.get(session_id):
                pending["project"] = project
        self._mark_cache_dirty()
        return True

    def move_to_project(self, index: int, project: str) -> bool:
        """index 兼容入口：先取 session_id 再按 id 定位（index 可能在并发插入后错位）。"""
        self._ensure_history_loaded()
        with self._history_lock:
            if not (0 <= index < len(self._history_sessions)):
                return False
            session_id = self._history_sessions[index].get("session_id")
        return self.move_to_project_by_id(session_id, project)

    def rename_project(self, old_name: str, new_name: str, *, workspaces: list[str] | None = None) -> bool:
        """重命名项目并同步更新所有会话记录。"""
        old_name = str(old_name or "").strip()
        new_name = str(new_name or "").strip()
        if not old_name or not new_name or old_name == new_name:
            return False
        self._ensure_history_loaded()

        if self._use_sqlite and self._session_store:
            self.flush()
            if not self._wait_inflight_saves():
                return False
        elif workspaces is not None:
            return False

        with self._history_lock:
            if self._use_sqlite and self._session_store:
                rename = getattr(self._session_store, "rename_project", None)
                kwargs = {"workspaces": workspaces} if workspaces is not None else {}
                if not callable(rename) or not rename(old_name, new_name, **kwargs):
                    return False
            for records in (self._history_sessions, self._failed_records.values()):
                for session in records:
                    if session.get("project", "默认项目") == old_name:
                        session["project"] = new_name
        if self._use_sqlite:
            self._refresh_db_signature()
        self._mark_cache_dirty()
        return True

    def archive_sessions_by_project(self, project: str) -> int:
        """批量归档指定项目的所有会话"""
        if self._use_sqlite and self._session_store:
            count = self._session_store.archive_sessions_by_project(project)
            # 同步内存缓存
            with self._history_lock:
                self._history_sessions = [s for s in self._history_sessions if s.get("project", "默认项目") != project]
                self._sync_session_index()
            self._mark_cache_dirty()
            return count
        return 0

    def archive_project(self, project_name: str) -> int:
        """旧同步入口也走同版归档，不能用旧缓存写文件后无条件删库。"""
        return sum(self._archive_session_record(record, project_name=project_name)
                   for record in self._project_records(project_name))

    def _write_archive_file(self, session: Dict, archived_by: str = "manual", *, written=None) -> bool:
        """把会话写入归档目录（jsonl+zstd；无共享状态，可在任意线程调用）。"""
        title = session.get("title", "未命名")
        last_time = session.get("last_time", datetime.now().strftime("%Y-%m-%d"))
        session_id = session.get("session_id", "unknown")

        safe_title = sanitize_filename(title[:50])
        date_str = last_time[:10] if last_time else datetime.now().strftime("%Y-%m-%d")
        filename = f"{date_str}_{safe_title}_{session_id}{ARCHIVE_SUFFIX}"

        archive_file = self.archive_dir / filename
        if archive_file.exists():
            archive_file = self.archive_dir / f"{uuid.uuid4().hex[:8]}_{filename}"
        temporary = self.archive_dir / f".{uuid.uuid4().hex}.tmp"

        try:
            session = dict(session)
            if not session.get("preview"):
                session["preview"] = _build_archive_preview(session.get("messages") or [], 50)
            write_session_archive(temporary, session, archived_by=archived_by)
            os.replace(temporary, archive_file)
            if written is not None:
                written[session_id] = archive_file
        except Exception:
            logger.warning(f"[HistoryManager] 归档失败: {archive_file}")
            return False
        finally:
            temporary.unlink(missing_ok=True)
        return True

    @staticmethod
    def _isolate_failed_archives(written, committed):
        """条件删除失败时保留副本供恢复，正常归档列表只展示提交成功的文件。"""
        successful = set(committed or ())
        for sid, path in written.items():
            if sid not in successful:
                try:
                    path.rename(path.with_name(f"{uuid.uuid4().hex}.{path.name}.incomplete"))
                except OSError as exc:
                    logger.warning(f"[HistoryManager] 无法隔离未完成的归档 {path}: {exc}")

    def _archive_session_record(self, session: Dict, project_name=None) -> bool:
        """同步归档入口：只有已经写入归档文件的同版会话才从库及缓存移除。"""
        sid = session.get("session_id") or ""
        if not sid:
            return False
        with self._archive_task_lock:
            if sid in self._archive_inflight_ids or self._removal_busy(sid) or self._archive_pending(sid):
                return False
            self._archive_inflight_ids.add(sid)
        try:
            if not self._wait_inflight_saves():
                return False
            written = {}
            version = self._write_archive_snapshot(session, project_name=project_name, written=written)
            if not version or not self._delete_archived_version(sid, version, project_name):
                self._isolate_failed_archives(written, ())
                return False
            with self._history_lock:
                self._forget_writes(sid)
                self._history_sessions = [s for s in self._history_sessions if s.get("session_id") != sid]
                self._index_remove(sid)
            self._mark_cache_dirty()
            self._refresh_db_signature()
            return True
        finally:
            with self._archive_task_lock:
                self._archive_inflight_ids.discard(sid)

    def archive_history(self, index: int) -> bool:
        """归档历史记录"""
        with self._history_lock:
            if not (0 <= index < len(self._history_sessions)):
                return False
            record = self._history_sessions[index]
        return self._archive_session_record(record)

    # ── 异步归档（读全量/序列化/写盘/删库转后台线程，主线程零 IO） ──

    def archive_session_ids_async(
        self,
        session_ids: List[str],
        on_done: Optional[Callable[[List[str]], None]] = None,
        *,
        archived_by: str = "manual",
    ) -> int:
        """后台归档一组会话（单会话/团队归档共用入口）。

        主线程只做索引查询与内存快照；读全量消息、序列化、写归档文件、
        删除 SQLite 行全部在后台线程完成（原实现在主线程同步执行，大会话/
        多会话项目归档时 UI 冻结）。完成回主线程移除内存记录后调用
        ``on_done(archived_ids)``（已归档并从库中删除的 session_id 列表）。

        archived_by: 归档来源（manual / auto），写入归档 header 供列表区分。

        Returns:
            本次受理并派发到后台的会话条数（0 = 未找到可归档记录或都在归档中）
        """
        self._ensure_history_loaded()
        ids = {sid for sid in (session_ids or []) if sid}
        if not ids:
            return 0
        with self._history_lock:
            records = [s for s in self._history_sessions if s.get("session_id") in ids]
        if not records:
            return 0
        return self._dispatch_archive_task(
            self._archive_snapshots(records), on_done=on_done, archived_by=archived_by
        )

    def configured_auto_archive(self, *, exclude_ids=None, on_done=None):
        """Apply the owner's archive policy; UI provides only currently displayed IDs."""
        from ..dependencies import base_settings
        from .session_auto_archive import resolve_auto_archive_days

        days = resolve_auto_archive_days(base_settings().session_auto_archive_days.value)
        if not days:
            return []
        candidates = self.auto_archive_scan(days, exclude_ids=exclude_ids, on_done=on_done)
        if candidates:
            logger.info(f"[AutoArchive] 派发自动归档 {len(candidates)} 个闲置会话（>{days} 天）")
        return candidates

    def auto_archive_scan(
        self,
        days: int,
        *,
        exclude_ids: Optional[Any] = None,
        on_done: Optional[Callable[[List[str]], None]] = None,
        now: Optional[float] = None,
    ) -> List[str]:
        """闲置会话自动归档：选出超过 days 天无活动的会话并派发后台归档。

        排除：exclude_ids（各窗口当前会话）、运行中会话、置顶、空会话、团队会话；
        判据见 ``session_auto_archive.select_auto_archive_sessions``。

        Returns:
            本次派发的 session_id 列表（无候选或全在归档中返回 []）
        """
        from .session_auto_archive import select_auto_archive_sessions

        try:
            days = int(days)
        except (TypeError, ValueError):
            return []
        if days <= 0:
            return []
        self._ensure_history_loaded()
        with self._history_lock:
            records = list(self._history_sessions)
            streaming = set(self._streaming_ids)
        candidates = select_auto_archive_sessions(
            records,
            now=time.time() if now is None else float(now),
            days=days,
            exclude_ids=exclude_ids,
            streaming_ids=streaming,
        )
        if not candidates:
            return []
        candidate_set = set(candidates)
        snapshots = self._archive_snapshots(
            [r for r in records if r.get("session_id") in candidate_set]
        )
        dispatched = self._dispatch_archive_task(
            snapshots, on_done=on_done, archived_by="auto"
        )
        if dispatched <= 0:
            return []
        return candidates

    def archive_sessions_by_run_id_async(
        self, run_id: str, on_done: Optional[Callable[[List[str]], None]] = None
    ) -> int:
        """后台归档团队 run 下全部成员会话（同步版本 archive_sessions_by_run_id 的异步入口）。"""
        if not run_id:
            return 0
        records = self.get_team_sessions_by_run_id(run_id)
        if not records:
            return 0
        return self._dispatch_archive_task(self._archive_snapshots(records), on_done=on_done, archived_by="manual")

    def _project_records(self, project_name):
        """全项目操作不能以历史面板的最近 N 条作为全部成员。"""
        if not project_name:
            raise ValueError("缺少项目名")
        self._ensure_history_loaded()
        read = getattr(self._session_store, "project_records", None)
        if not callable(read):
            return self.get_history_list(project_name, with_messages=True)
        # 数据库投影才是项目归属的事实源。旧窗口的历史缓存可能仍持有已移动/删除的记录。
        with self._history_lock:
            rows = read(project_name)
            if rows is None:
                raise OSError("读取项目会话失败")
            records = {row["session_id"]: row for row in rows}
            pending = self._failed_records.keys() | self._failed_parts.keys()
            if self._pending_save_session_id:
                pending.add(self._pending_save_session_id)
            for sid in pending:
                row = self._failed_records.get(sid) or self._history_by_id.get(sid)
                if sid in records or (row and (row.get("project") or "默认项目") == project_name):
                    raise OSError("项目中存在尚未提交的会话，请在保存成功后重试")
            return list(records.values())

    def archive_project_async(
        self,
        project_name: str,
        on_done: Optional[Callable[..., None]] = None,
        cleanup_project: Optional[Callable[[str], bool]] = None,
        *,
        report_status: bool = False,
    ) -> int:
        """后台归档整个项目：先写每条会话的归档 JSON，全成功后再清理项目关联数据。

        cleanup_project：项目级清理函数（默认用存储层 force_cleanup_project），
        清 sessions / project_workdir / key_documents / extras，防归档项目复活。
        部分会话写盘失败时不清项目级数据，只删已成功归档的会话（项目保留可重试）。

        Returns:
            本次受理并派发到后台的会话条数（项目无会话时仍派发清理任务，返回 0）
        """
        snapshots = self._archive_snapshots(self._project_records(project_name))
        accepted = self._dispatch_archive_task(
            snapshots, on_done=on_done, project_name=project_name, cleanup_project=cleanup_project,
            report_status=report_status,
        )
        # 界面只关心是否受理。空项目仍要异步清理工作目录。
        if report_status:
            return not snapshots or bool(accepted)
        return accepted

    def delete_project(self, project_name: str, cleanup_project=None) -> bool:
        return self.remove_project(project_name, cleanup_project) is not None

    def remove_project(
        self,
        project_name: str,
        cleanup_project: Optional[Callable[[str], bool]] = None,
    ) -> list[str] | None:
        """永久删除项目：等待在飞保存后清理库内关联数据与内存记录。

        cleanup_project：项目级清理函数（默认用存储层 force_cleanup_project），
        清 sessions / project_workdir / key_documents / extras，防项目复活。
        """
        if not project_name:
            return None
        self._ensure_history_loaded()
        if not self._wait_inflight_saves():
            return None
        removed_ids = {row["session_id"] for row in self._project_records(project_name)}
        with self._archive_task_lock:
            if any(sid in self._archive_inflight_ids or self._removal_busy(sid) for sid in removed_ids):
                return None
            self._archive_inflight_ids.update(removed_ids)
        try:
            if self._delete_project_records(project_name, cleanup_project, removed_ids):
                return sorted(removed_ids)
            return None
        finally:
            with self._archive_task_lock:
                self._archive_inflight_ids.difference_update(removed_ids)

    def _delete_project_records(self, project_name, cleanup_project, removed_ids) -> bool:
        store = self._session_store if self._use_sqlite else None
        if store is not None:
            force = cleanup_project or getattr(store, "force_cleanup_project", None)
            try:
                cleanup = getattr(store, "cleanup_project_snapshot", None)
                if cleanup_project is None and cleanup:
                    ok = cleanup(project_name, removed_ids)
                elif callable(force):
                    ok = bool(force(project_name))
                else:
                    ok = all(history_storage.delete(store, sid) for sid in removed_ids)
            except Exception as e:
                logger.warning(f"[HistoryManager] 删除项目清理失败 {project_name}: {e}")
                ok = False
            if not ok:
                return False
        with self._history_lock:
            if removed_ids:
                self._history_sessions = [s for s in self._history_sessions if s.get("session_id") not in removed_ids]
            for sid in removed_ids:
                self._forget_writes(sid)
                self._index_remove(sid)
            if self._pending_save_session_id in removed_ids:
                self._pending_save_session_id = None
                self._cancel_save_timer()
            self._mark_cache_dirty()
        self._refresh_db_signature()
        return True

    @staticmethod
    def _archive_snapshots(records: List[Dict]) -> List[Dict]:
        """主线程：给待归档记录做快照（内存里的消息深拷贝，防后台序列化与主线程并发改）。"""
        snapshots: List[Dict] = []
        for rec in records:
            snap = dict(rec)
            msgs = snap.get("messages")
            if msgs and not snap.get("_messages_released"):
                snap["messages"] = copy.deepcopy(msgs)
            else:
                snap["messages"] = []
            snapshots.append(snap)
        return snapshots

    def set_session_removal_guard(self, guard) -> None:
        """每个会话执行环境分别登记，后来的后台通道不能覆盖前端的归档保护。"""
        from weakref import WeakMethod

        guards = [item for item in self._session_removal_guards if item() is not None and item() != guard]
        self._session_removal_guards = [*guards, WeakMethod(guard)]

    def is_archiving(self, sid: str) -> bool:
        with self._archive_task_lock:
            return sid in self._archive_inflight_ids

    def begin_session_send(self, sid: str) -> bool:
        """在检查归档与服务登记 running/queued 之间保留发送资格。"""
        with self._archive_task_lock:
            if sid in self._archive_inflight_ids:
                return False
            self._submitting_sessions[sid] = self._submitting_sessions.get(sid, 0) + 1
            return True

    def end_session_send(self, sid: str) -> None:
        with self._archive_task_lock:
            count = self._submitting_sessions.pop(sid, 0)
            if count > 1:
                self._submitting_sessions[sid] = count - 1

    def _removal_busy(self, sid: str) -> bool:
        return sid in self._submitting_sessions or any(
            guard(sid) for ref in self._session_removal_guards if (guard := ref()) is not None
        )

    def _archive_pending(self, sid):
        return sid == self._pending_save_session_id or sid in self._failed_records or sid in self._failed_parts

    def _dispatch_archive_task(
        self,
        snapshots: List[Dict],
        *,
        on_done: Optional[Callable[[List[str]], None]] = None,
        project_name: Optional[str] = None,
        cleanup_project: Optional[Callable[[str], bool]] = None,
        archived_by: str = "manual",
        report_status: bool = False,
    ) -> int:
        with self._archive_task_lock:
            fresh = []
            for snap in snapshots:
                sid = snap.get("session_id") or ""
                if sid and (sid in self._archive_inflight_ids or self._removal_busy(sid) or self._archive_pending(sid)):
                    if archived_by == "auto":
                        continue
                    return 0  # 手动整组受理，避免只归档部分成员或误清整个项目
                fresh.append(snap)
            if snapshots and not fresh:
                return 0
            task_ids = [snap.get("session_id") or "" for snap in fresh]
            self._archive_inflight_ids.update(sid for sid in task_ids if sid)
        with self._archive_task_lock:
            self._archive_task_seq += 1
            task_id = self._archive_task_seq
            if on_done is not None:
                self._archive_task_callbacks[task_id] = (on_done, report_status)
            self._archive_task_ids[task_id] = task_ids

        def _worker():
            try:
                self._run_archive_task(task_id, fresh, project_name, cleanup_project, archived_by)
            except Exception:
                logger.exception("[HistoryManager] 后台归档任务异常")
                try:
                    self._archive_write_signals.finished.emit(task_id, None)
                except Exception:
                    pass

        threading.Thread(target=_worker, daemon=True, name="history-archive").start()
        return len(fresh)

    def _run_archive_task(self, task_id, snapshots, project_name, cleanup_project, archived_by="manual"):
        """后台线程：写归档文件后以同版指纹条件删库，不能删掉其他写入端的新内容。"""
        if not self._wait_inflight_saves():
            self._archive_write_signals.finished.emit(task_id, None)
            return
        versions, written = {}, {}
        for snap in snapshots:
            sid = snap.get("session_id") or ""
            version = self._write_archive_snapshot(
                snap, archived_by=archived_by, project_name=project_name, written=written
            )
            if version and sid:
                if project_name is None and not self._delete_archived_version(sid, version):
                    continue
                versions[sid] = version
        archived_ids = list(versions)
        if project_name is not None and self._use_sqlite and self._session_store is not None:
            archived_ids = self._cleanup_archived_project(project_name, len(snapshots), versions, cleanup_project)
        self._isolate_failed_archives(written, archived_ids)
        try:
            self._archive_write_signals.finished.emit(task_id, archived_ids)
        except Exception:
            pass

    def _write_archive_snapshot(self, snap: Dict, archived_by: str = "manual", project_name=None, *, written=None):
        """读取并写出同版完整会话；返回存储层的归档版本，不将指纹写入文件。"""
        sid = snap.get("session_id") or ""
        if not sid or self._archive_pending(sid):
            return None
        session = snap if snap.get("messages") else None
        version = True  # 纯内存历史没有需条件删除的持久层。
        if self._use_sqlite:
            read = getattr(self._session_store, "read_for_archive", None)
            if not callable(read) or not (result := read(sid)):
                # 不支持同版读取/删除的插件不能保证归档后不丢数据，保留原记录。
                return None
            session, version = result
            if not isinstance(version, str) or not version or not session:
                return None
            if not history_storage.complete(session, sid):
                return None
            if project_name is not None and (session.get("project") or "默认项目") != project_name:
                return None
        if session is None:
            if snap.get("message_count"):
                logger.warning(f"[HistoryManager] 归档前读取会话全量失败，跳过: {sid}")
                return None
            session = snap
        return version if self._write_archive_file(session, archived_by=archived_by, written=written) else None

    def _delete_archived_version(self, sid, version, project_name=None) -> bool:
        if self._archive_pending(sid):
            return False
        if not self._use_sqlite:
            return True
        delete = getattr(self._session_store, "delete_archived_session", None)
        try:
            return bool(callable(delete) and delete(sid, version, project_name))
        except Exception as e:
            logger.warning(f"[HistoryManager] 归档后条件删除失败 {sid}: {e}")
            return False

    def _load_session_from_store(self, session_id: str) -> Optional[Dict]:
        """后台线程：从存储读完整会话（全列 + 全量消息含 extras 合并）。"""
        store = self._session_store
        if store is None or not session_id:
            return None
        try:
            if isinstance(store, SessionFullReadCapability):
                full = store.get_full_session(session_id)
                return full if history_storage.complete(full, session_id) else None
            full = history_storage.read(store, session_id)
        except Exception as e:
            logger.warning(f"[HistoryManager] 归档读取会话失败 {session_id}: {e}")
            return None
        if full is None or not history_storage.complete(full, session_id):
            return None
        msgs = full["messages"]
        load_extras = getattr(store, "load_msg_extras", None)
        if callable(load_extras):
            try:
                extras = load_extras(session_id)
            except Exception as e:
                logger.warning(f"[HistoryManager] 归档读取会话 extras 失败 {session_id}: {e}")
                return None
            if extras:
                try:
                    from ..store.session_repository import merge_extras_into

                    merge_extras_into(msgs, extras)
                except Exception as e:
                    logger.warning(f"[HistoryManager] 归档合并会话 extras 失败 {session_id}: {e}")
                    return None
        return full

    def _cleanup_archived_project(self, project_name, total, versions, cleanup_project=None):
        """只有完整项目成员与所归档版本都未变化才允许项目级清理。"""
        versions = {sid: version for sid, version in versions.items() if not self._archive_pending(sid)}
        store = self._session_store
        if store is None:
            return list(versions)
        if len(versions) == total:
            # 旧回调只有项目名，无法原子核对成员和正文版本，不允许回退无条件删库。
            cleanup = getattr(store, "cleanup_archived_project", None)
            if cleanup_project is not None or not callable(cleanup):
                return None
            try:
                return list(versions) if cleanup(project_name, versions) else None
            except Exception as e:
                logger.warning(f"[HistoryManager] 归档项目清理失败 {project_name}: {e}")
                return None
        # 部分写盘失败：只删除版本和归属都与已写文件一致的会话，其余原样保留。
        return [sid for sid, version in versions.items() if self._delete_archived_version(sid, version, project_name)]

    def _on_archive_write_finished(self, task_id: int, archived_ids: list | None):
        """主线程槽：后台归档结束 → 移除内存记录 + 缓存置脏 + 回调。"""
        ids = [sid for sid in (archived_ids or []) if sid]
        try:
            if ids:
                id_set = set(ids)
                with self._history_lock:
                    self._history_sessions = [
                        s for s in self._history_sessions if s.get("session_id") not in id_set
                    ]
                    for sid in ids:
                        self._forget_writes(sid)
                        self._index_remove(sid)
                self._mark_cache_dirty()
                self._refresh_db_signature()
                if self._pending_save_session_id in id_set:
                    self._pending_save_session_id = None
                    self._cancel_save_timer()
        except Exception:
            logger.exception("[HistoryManager] 归档完成回主线程处理异常")
        finally:
            callback = self._archive_task_callbacks.pop(task_id, None)
            task_ids = self._archive_task_ids.pop(task_id, [])
            try:
                if callback is not None:
                    notify, report_status = callback
                    if report_status:
                        notify(ids, archived_ids is not None and len(ids) == len(task_ids))
                    else:
                        notify(ids)
            except Exception:
                logger.exception("[HistoryManager] 归档完成回调异常")
            finally:
                # 宿主完成解绑、销毁旧引擎之前，仍禁止旧会话发起新请求。
                with self._archive_task_lock:
                    self._archive_inflight_ids.difference_update(task_ids)

    def delete_history_by_id(self, session_id: str, *, missing_ok: bool = False) -> bool:
        """永久删除历史记录。等待已交给后台的旧快照，避免删除后被写回。"""
        with self._archive_task_lock:
            if session_id in self._archive_inflight_ids or self._removal_busy(session_id):
                return False
            self._archive_inflight_ids.add(session_id)
        try:
            return self._delete_history_record(session_id, missing_ok=missing_ok)
        finally:
            with self._archive_task_lock:
                self._archive_inflight_ids.discard(session_id)

    def _delete_history_record(self, session_id: str, *, missing_ok: bool) -> bool:
        self._ensure_history_loaded()
        if not self._wait_inflight_saves():
            return False
        with self._history_lock:
            index = self.find_index_by_session_id(session_id)
            if index is None and not missing_ok:
                return False
            if self._use_sqlite and (
                self._session_store is None or not history_storage.delete(self._session_store, session_id)
            ):
                return False
            self._forget_writes(session_id)
            if self._pending_save_session_id == session_id:
                self._pending_save_session_id = None
                self._cancel_save_timer()
            if index is not None:
                self._history_sessions.pop(index)
                self._index_remove(session_id)
            self._mark_cache_dirty()
            return True

    def remove_session(self, session_id: str, release_messages_only: bool = True) -> bool:
        """从内存缓存移除会话记录（或仅释放其消息体）。

        内存泄漏修复（P0-1）：HistoryManager 全局单例 _history_sessions 在
        删除会话/关闭标签时不清理，导致已删除会话的全量消息驻留内存。

        Args:
            session_id: 目标会话 ID
            release_messages_only: True 仅释放可从存储恢复的消息，保留历史元数据。
                未启用存储时，正文只有这一份，跳过回收并返回 False。
                False 完全移除该记录并标记缓存脏。

        Returns:
            是否找到并处理了该会话
        """
        if not session_id:
            return False
        self._ensure_history_loaded()
        with self._history_lock:
            if release_messages_only and (not self._use_sqlite or self._session_store is None):
                return False
            index = self.find_index_by_session_id(session_id)
            if index is not None:
                s = self._history_sessions[index]
                if self._failed_records.get(session_id) is s:
                    # 同线程的存储回调仍可能在读取这条记录。
                    return False
                if self._pending_save_session_id == session_id:
                    self._do_save()
                if release_messages_only:
                    if s.get("messages"):
                        s["messages"] = []
                        # 🛡️ 释放态标记：_do_save / flush_async 的空消息守卫据此
                        # 区分「内存已释放、无数据可写」与「显式清空、就是要写空」。
                        # 由 _build_session_record 重建记录时自然清除。
                        s["_messages_released"] = True
                        if not s.get("preview"):
                            self._mark_cache_dirty()
                else:
                    self._history_sessions.pop(index)
                    self._index_remove(session_id)
                    self._mark_cache_dirty()
                return True
        return False

    def release_messages_except(self, active_session_ids: set, extra_skip: "set | None" = None) -> int:
        """释放非活跃会话在内存中的消息体（保留元数据，SQLite 懒加载回填）。

        [MEM] messages 所有权收敛（批 IV）：唯一权威释放入口。

        - 调用方只需提供「活跃 session_id 集合」（通常 = SessionManager 当前持有）
        - 仅回收可从存储恢复的非活跃正文，并打 _messages_released 标记
        - 关窗 / 多窗口 / 跨进程场景自动覆盖，无 UI 层重复实现

        守卫语义（与 remove_session(release_messages_only=True) 一致）：
        messages 置空 + _messages_released=True；_do_save / flush_async 的
        空消息守卫据此区分「释放态」与「显式清空」。
        ⚠️ 本标记打在 session record dict 上，与 ChatSession._messages_released
        实例属性完全无关（历史命名撞车，不可混用）。

        Args:
            active_session_ids: 需保留消息体的 session_id 集合
            extra_skip: 额外跳过的 session_id 集合（如 closeEvent 正在后台
                flush 的 pending 会话——归档导入的 pending 不属任何窗口，
                必须由此参数传入）
        Returns:
            本次释放的会话数
        """
        self._ensure_history_loaded()
        # 未启用存储或初始化失败时，历史记录本身是唯一副本。
        if not self._use_sqlite or self._session_store is None:
            return 0
        # 回收是尽力而为。不要让界面等待写盘锁，也不要在后台正写正文时修改记录。
        lock = self._get_history_lock()
        if not lock.acquire(blocking=False):
            return 0
        try:
            return self._release_inactive_messages(active_session_ids | (extra_skip or set()))
        finally:
            lock.release()

    def _release_inactive_messages(self, keep: set[str]) -> int:
        pending_id = getattr(self, "_pending_save_session_id", None)
        committing = getattr(self, "_failed_records", {})
        released = 0
        preview_changed = False
        for session in self._history_sessions:
            sid = session.get("session_id")
            if not sid or sid in keep or not session.get("messages"):
                continue
            # RLock 允许同线程的存储回调重入。独立的失败副本不妨碍释放缓存。
            if sid == pending_id or committing.get(sid) is session:
                continue
            session["messages"] = []
            session["_messages_released"] = True
            released += 1
            if not session.get("preview"):
                preview_changed = True
        if preview_changed:
            self._mark_cache_dirty()
        if released:
            logger.debug(f"[Memory] release_messages_except 释放 {released} 个非活跃会话消息")
        return released

    def archive_sessions_by_run_id(self, run_id: str) -> int:
        """按团队 run_id 归档该 run 下全部成员会话。

        复用 _archive_session_record 的归档流程（写归档 JSON + 从内存/SQLite 删除），
        与归档区"逐条显示成员会话"保持一致（归档区不做合并）。

        Args:
            run_id: 团队运行标识

        Returns:
            成功归档的会话数量
        """
        if not run_id:
            return 0
        sessions = self.get_team_sessions_by_run_id(run_id)
        count = 0
        for session in sessions:
            if self._archive_session_record(session):
                count += 1
        return count

    def import_from_json(self, file_path: str) -> Optional[Dict]:
        """
        从会话文件导入会话（旧 .json 或新 .jsonl.zst 归档）

        Args:
            file_path: 会话文件路径

        Returns:
            导入的会话数据，失败返回 None
        """
        try:
            # 导入后会立即刷新历史面板，因此必须先完成懒加载，防止刷新时覆盖尚未落盘的导入记录。
            self._ensure_history_loaded()

            if str(file_path).endswith(ARCHIVE_SUFFIX):
                # 新格式归档（jsonl+zstd）：读 header + 逐行消息
                data = read_session_archive(Path(file_path), strict=True)
            else:
                with open(file_path, "r", encoding="utf-8") as f:
                    content = f.read()
                    data = base_resources.deserialize_from_json(json.loads(content))

            if not isinstance(data, dict):
                logger.warning(f"[HistoryManager] 导入失败，非法的会话数据格式: {file_path}")
                return None

            session = self._normalize_single_session(data)
            self._import_record(session, source=Path(file_path))
            if not self._use_sqlite:
                # 仅内存模式没有落盘确认，调用方必须保留原始文件。
                return dict(session, _keep_source=True)
            return session

        except json.JSONDecodeError as e:
            logger.error(f"[HistoryManager] JSON 解析失败: {e}")
            return None
        except Exception as e:
            logger.error(f"[HistoryManager] 导入失败: {e}")
            return None

    def _import_record(self, session, *, source=None, bundle=None):
        """导入是新增操作。已存在的 ID 不直接替换，库外的旧会话也要检查。"""
        sid = session["session_id"]
        with self._history_lock:
            present = sid in self._history_by_id or sid in self._failed_records
            if not present and self._use_sqlite:
                # 导入不能只查最近的索引。没有轻量表头接口的引擎必须按 ID 查完整记录。
                if not history_storage.ready(self._session_store):
                    raise OSError("存储未就绪，无法确认导入会话是否已存在")
                present = self.get_session_header(sid) is not None
            if source is not None and not present:
                present = any(
                    path != source and archive_stem(path).endswith("_" + sid)
                    for path in archive_paths(self.archive_dir)
                )
            copied = present or self.is_archiving(sid)
            if copied:
                sid = session["session_id"] = uuid.uuid4().hex
                session["title"] = f"[导入副本] {session['title']}"
            if bundle is not None:
                from .project_transfer import restore_images

                restore_images(bundle, session, base_paths.get_app_data_dir())
            self._invalidate_snapshot(sid)
            self._history_sessions.insert(0, session)
            self._history_by_id[sid] = session
            self._mark_cache_dirty()
            try:
                if self._use_sqlite and not self.writes_message_log:
                    # 恢复成功后界面会删除原归档，旧存储也必须等写入确认。
                    with self._save_write_lock:
                        if not history_storage.save(self._session_store, copy.deepcopy(session)):
                            raise OSError("导入会话未能写入磁盘")
                    self._refresh_db_signature()
                elif self.writes_message_log:
                    self._schedule_save(sid)
            except Exception:
                # 已登记的失败写入仍归重试队列处理。未受理的记录不能出现在已导入列表。
                if sid not in self._failed_records:
                    self._history_sessions = [r for r in self._history_sessions if r["session_id"] != sid]
                    self._mark_cache_dirty()
                raise
            self._trim_history()
            return copied

    def _normalize_single_session(self, data: Dict) -> Dict:
        """规范化单个会话数据"""
        fallback_ts = data.get("last_time") or data.get("saved_at") or datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # 规范化消息
        if not history_storage.has_complete_body(data):
            raise ValueError("导入文件缺少完整的消息列表")
        raw = data["messages"]
        messages = merge_session_messages(raw)
        if len(messages) != len(raw):
            raise ValueError("部分消息无法还原，保留原文件")
        messages = self._ensure_message_timestamps(messages, fallback_ts)

        # 构建规范化会话
        session = {
            "session_id": data.get("session_id") or uuid.uuid4().hex[:8],
            "saved_at": data.get("saved_at") or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "title": data.get("title") or data.get("topic_summary") or "导入的对话",
            "last_time": self._extract_last_message_time(messages) or fallback_ts,
            "messages": messages,
            "message_count": self._count_conversation_pairs(messages),
            "compaction_state": dict(data.get("compaction_state") or {}),
            "compaction_cache": dict(data.get("compaction_cache") or {}),
            "system_prompt": data.get("system_prompt") or "",
            "project": data.get("project", "默认项目"),
            "context_usage": base_tokens.count_messages_tokens(messages),
        }

        session.update(
            user_edited_title=bool(data.get("user_edited_title")),
            pinned=bool(data.get("pinned")),
            metadata=dict(data.get("metadata") or {}),
            last_user_ts=extract_last_user_ts(messages),
            preview=extract_message_preview(messages),
        )
        for field in ("team_name", "team_run_id", "agent_name", "team_members", *_API_USAGE_FIELDS):
            if field in data:
                session[field] = data[field]

        return session

    # ============================================================
    # 归档扫描 API（异步，线程安全）
    # ============================================================

    def get_archived_session_count(self) -> int:
        """快速获取归档文件数量（仅 glob，不读内容；含新 .jsonl.zst 与旧 .json）。

        用于在异步扫描期间显示骨架屏占位的初始数量。
        """
        if not self.archive_dir.exists():
            return 0
        try:
            return len(archive_paths(self.archive_dir))
        except Exception:
            return 0

    def scan_archives_async(self, callback: Callable[[List[Dict]], None]) -> int:
        """异步扫描归档目录，结果通过 callback 在主线程交付。

        - 全部 I/O + JSON 解析在后台 QRunnable 线程完成
        - 已读取过的文件按 mtime 命中缓存，不会被重复打开
        - 若在结果返回前再次调用，旧回调被新回调覆盖、request_id 自增，
          旧结果会通过 request_id 校验自动丢弃

        Args:
            callback: 接收 enriched_list 的主线程回调

        Returns:
            request_id（用于测试/调试追踪）
        """
        with self._archive_cache_lock:
            self._current_scan_request_id += 1
            request_id = self._current_scan_request_id

        # 主线程内赋值，与 _on_archive_scan_finished 都在主线程执行，无竞争。
        self._pending_archive_callback = callback

        task = _ArchiveScanTask(
            archive_dir=self.archive_dir,
            cache=self._archive_meta_cache,
            cache_lock=self._archive_cache_lock,
            request_id=request_id,
            signals=self._archive_scan_signals,
        )
        dispatch.tasks.start(task)
        return request_id

    def _on_archive_scan_finished(self, request_id: int, enriched: List[Dict]) -> None:
        """后台扫描完成的主线程回调（Qt signal handler）。"""
        with self._archive_cache_lock:
            current_id = self._current_scan_request_id
        if request_id != current_id:
            # 过期结果：用户已切换 tab 或重新触发扫描
            logger.debug(f"[HistoryManager] 丢弃过期归档扫描结果: req={request_id} current={current_id}")
            return
        callback = self._pending_archive_callback
        self._pending_archive_callback = None
        if callback is None:
            return
        try:
            callback(enriched)
        except Exception as e:
            logger.exception(f"[HistoryManager] 归档扫描回调异常: {e}")


    def get_archived_sessions(self, *, include_metadata: bool = False) -> List[Dict]:
        """同步获取归档列表（兼容旧调用方，UI 层请优先使用 scan_archives_async）。

        默认只返回路径、文件名、会话 ID 和标题。侧栏可请求同一份缓存中的项目、预览及时间。
        该方法阻塞主线程：先调用 get_archived_session_count 提示归零。
        仅在插件/测试场景下使用。
        """
        archived_files: List[Dict] = []
        if not self.archive_dir.exists():
            return archived_files

        # 排序复用循环中取得的 mtime，避免再次访问每个文件。
        staged: List[Tuple[float, Dict]] = []
        try:
            for json_file in archive_paths(self.archive_dir):
                fp_str = str(json_file)
                try:
                    mtime = os.path.getmtime(fp_str)
                except OSError:
                    mtime = 0.0
                # 优化点：原行为每次调用都 open+read+parse 全部归档 JSON（主线程
                # N 次全量读盘，归档一多插件侧每次取列表都是整目录 I/O）；新行为
                # 按 mtime 复用解析结果——文件未变（mtime 相等）直接取缓存，只有
                # 新增/变更文件才读盘。缓存写入与后台 _ArchiveScanTask 同结构
                # （含 last_time/message_count/preview/project 全键），双写者键集
                # 一致，避免窄缓存污染异步扫描的 enrich 字段；坏文件不进缓存，
                # mtime 变化后仍会重试（读回内容与原实现逐字段一致）。
                with self._archive_cache_lock:
                    cached = self._archive_meta_cache.get(fp_str)
                info: Optional[Dict] = None
                if cached is not None and cached[0] == mtime:
                    info = cached[1]
                if info is None:
                    try:
                        data = read_archive_header(json_file)
                        info = {
                            "session_id": data.get("session_id", ""),
                            "title": data.get("title", archive_stem(json_file)[:50]),
                            "last_time": data.get("last_time", ""),
                            "message_count": data.get("message_count", 0),
                            "preview": data.get("preview", ""),
                            "project": data.get("project", ""),
                        }
                        with self._archive_cache_lock:
                            _archive_meta_put(self._archive_meta_cache, fp_str, (mtime, info))
                    except Exception:
                        logger.error(f"[HistoryManager] 读取归档文件失败: {json_file}")
                        continue
                archived_files.append(
                    {
                        "path": fp_str,
                        "name": json_file.name,
                        "session_id": info.get("session_id", ""),
                        "title": info.get("title", archive_stem(json_file)[:50]),
                    }
                )
                if include_metadata:
                    archived_files[-1].update(
                        project=info.get("project", ""),
                        preview=info.get("preview", ""),
                        last_time=info.get("last_time", ""),
                    )
                staged.append((mtime, archived_files[-1]))
        except Exception:
            pass

        staged.sort(key=lambda x: x[0], reverse=True)
        archived_files = [item for _, item in staged]
        return archived_files

    def get_session_by_index(self, index: int) -> Optional[List[Dict]]:
        if 0 <= index < len(self._history_sessions):
            session = self._history_sessions[index]
            # 💡 如果 messages 为空（轻量模式），通过 session_id 懒加载
            if not session.get("messages"):
                session_id = session.get("session_id")
                if session_id:
                    full_session = self.get_session_by_session_id(session_id)
                    if full_session is None:
                        return None
                    session = full_session
            fallback_ts = (
                session.get("last_time") or session.get("saved_at") or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            )
            return self._ensure_message_timestamps(
                merge_session_messages(session.get("messages", [])),
                fallback_ts,
            )
        return None


    def get_pin_state(self, session_id: str) -> Optional[bool]:
        """只读历史元数据，None 表示当前对话尚未进入历史。"""
        self._ensure_history_loaded()
        with self._history_lock:
            record = self._history_by_id.get(session_id)
            return None if record is None else bool(record.get("pinned"))

    def set_session_pinned(self, session_id: str, pinned: bool) -> bool:
        """先提交置顶列，成功后再发布新的列表版本。"""
        if not session_id or self.is_archiving(session_id):
            return False
        self._ensure_history_loaded()
        pinned = bool(pinned)
        with self._edit_header(session_id):
            record = self._history_by_id.get(session_id)
            if record is None:
                return False
            if bool(record.get("pinned")) == pinned:
                return True
            if self._use_sqlite:
                try:
                    update = getattr(self._session_store, "update_session_pinned", None)
                    if update:
                        if not update(session_id, pinned):
                            return False
                    elif not history_storage.edit(
                        self._session_store, session_id, self._pending_body(session_id), pinned=pinned
                    ):
                        return False
                except Exception as exc:
                    logger.warning(f"[HistoryManager] update_session_pinned 失败: {exc}")
                    return False
            record["pinned"] = pinned
            if pending := self._failed_records.get(session_id):
                pending["pinned"] = pinned
            self._mark_cache_dirty()
        self._refresh_db_signature()
        return True

    def get_project_list(self) -> List[str]:
        """全部项目名（排序返回；供历史页项目切换器）

        SQLite 模式走 sessions ∪ project_workdir 权威口径（与 get_projects 查重
        口径一致）：新建项目只写 project_workdir（工作目录），首轮对话后才落
        sessions；若只从会话聚合，空项目在切换当前项目后会从列表消失，且因
        查重命中而无法重建同名（2026-09-13 修复）。
        """
        if self._use_sqlite and self._session_store and history_storage.ready(self._session_store):
            return sorted(p for p in self._session_store.get_projects() if p)
        self._ensure_history_loaded()
        self._deduplicate_history_sessions()
        projects = {(s.get("project") or "默认项目").strip() or "默认项目" for s in self._history_sessions}
        return sorted(projects)

    def find_index_by_session_id(self, session_id: str) -> Optional[int]:
        """根据 session_id 查找索引（仅供展示/判定，写入请用 update_session_by_id）

        dict 索引命中后用 is 比对列表元素定位，避免按值相等误命中（O(n) 但只比引用）。
        """
        if not session_id:
            return None
        with self._history_lock:
            record = self._history_by_id.get(session_id)
            if record is None:
                return None
            for i, session in enumerate(self._history_sessions):
                if session is record:
                    return i
        return None

    def _pending_body(self, sid):
        """持历史锁调用。返回尚未提交的完整记录，显式清空也是完整记录。"""
        if sid in self._streaming_ids:
            return None
        queued = self._failed_records.get(sid) or self._whole_writes.get(sid)
        if queued is None and self._pending_save_session_id != sid:
            return None
        current = self._history_by_id.get(sid)
        if current is not None and "messages" in current and not current.get("_messages_released"):
            return current
        return queued

    def _cached_record(self, session_id):
        """区分确实清空、轻量占位和正在写入的完整快照。"""
        with self._history_lock:
            record = self._history_by_id.get(session_id)
            if record and session_id in self._streaming_ids:
                # 库内流式片段比内存索引新。
                return {**record, "messages": []}, False
            pending = self._pending_body(session_id)
            if pending is not None:
                # 不将重试队列的可变副本交给调用方。
                return (pending if pending is record else copy.deepcopy(pending)), True
            return record, bool(record and record.get("messages"))

    def peek_session_record(self, session_id: str) -> Optional[Dict]:
        """读取内存索引，可含完整消息；缺失时不补读正文。"""
        return self._cached_record(session_id)[0]

    def frontend_session_hover(self, session_id: str) -> dict:
        """当前内存索引的悬停投影；不要读取、传输或保留完整会话正文。"""
        record = self.peek_session_record(session_id)
        if not record:
            return {}
        return {
            key: record.get(key) or ""
            for key in ("session_id", "title", "project", "worktree_path", "preview", "last_user_ts", "last_time")
        }

    def prepare_branch_save(self, messages: list):
        from contextlib import nullcontext

        store = self._session_store
        if isinstance(store, SessionBranchSaveCapability):
            merged = merge_session_messages(messages)
            return store.prepare_branch_save(self._ensure_message_timestamps(merged, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        return nullcontext()

    def get_session_header(self, session_id: str, *, allow_full_read: bool = True) -> dict | None:
        """优先使用内存中的变更。交互导航探测索引外会话时不得回退到整篇读取。"""
        if not session_id:
            return None
        record = self.peek_session_record(session_id)
        if record is None:
            store = self._session_store
            if isinstance(store, SessionHeaderCapability):
                return store.get_session_header(session_id)
            if not allow_full_read:
                return None
            record = self.get_session_by_session_id(session_id, cache_messages=False)
        if record is None:
            return None
        fields = (
            "session_id",
            "title",
            "name",
            "project",
            "message_count",
            "last_time",
            "worktree_path",
            "workdir",
            "metadata",
            "content_version",
            "team_run_id",
            "team_name",
            "agent_name",
            "team_members",
            "pinned",
            "user_edited_title",
            "context_usage",
            *_API_USAGE_FIELDS,
        )
        return {key: record[key] for key in fields if key in record}

    def peek_session_messages(self, session_id: str) -> Optional[List[Dict]]:
        """仅查当前内存记录，未命中交由聊天窗口的后台读取路径处理。"""
        record, complete = self._cached_record(session_id)
        return record["messages"] if complete else None

    def _read_session_open_record(self, session_id: str):
        """统一后端快照入口；兼容只提供 get 的存储，不返回释放后的空正文。"""
        record = self.get_session_by_session_id(session_id, cache_messages=False)
        if record is None or (not record.get("messages") and record.get("_messages_released")):
            # 真空会话是合法记录；只在缺失或轻量占位时回到基础存储契约。
            store = self._session_store
            if store is not None and history_storage.ready(store):
                fallback = store.get(session_id)
                if fallback is not None:
                    if not history_storage.complete(fallback, session_id):
                        raise OSError("存储返回的会话编号或正文不完整，请稍后重试")
                    return copy.deepcopy(fallback)
            if record and record.get("_messages_released"):
                return None
        return record

    def prepare_session_open(self, session_id: str):
        """后台读一次。只暂存最近一次打开的原始记录，界面拿到独立副本。"""
        with self._history_lock:
            epoch = self._cache_epoch
        record = self._read_session_open_record(session_id)
        if not record:
            return record
        ticket = uuid.uuid4().hex
        with self._history_lock:
            if epoch != self._cache_epoch or session_id in self._streaming_ids:
                return record
            self._prepared_open = (ticket, session_id, epoch, record)

        def expire():
            with self._history_lock:
                pending = self.__dict__.get("_prepared_open")
                if pending and pending[0] == ticket:
                    self._prepared_open = None

        dispatch.call_later(15000, expire)
        return {**copy.deepcopy(record), "_open_ticket": ticket}

    def consume_session_open(self, session_id: str, ticket: str):
        """切换只能消费同一版本的后端快照。换代、撤销、流式追加均回源。"""
        with self._history_lock:
            pending = self.__dict__.get("_prepared_open")
            if pending and pending[:2] == (ticket, session_id):
                self._prepared_open = None
                if pending[2] == self._cache_epoch and session_id not in self._streaming_ids:
                    return pending[3]
        return self._read_session_open_record(session_id)

    def get_session_by_session_id(self, session_id: str, *, cache_messages: bool = True) -> Optional[Dict]:
        """内存优先读取记录。打开聊天时由调用方持有从磁盘读取的正文，列表可继续只持有元数据。"""
        if not session_id:
            return None
        record, complete = self._cached_record(session_id)
        if complete:
            return record
        # 轻量索引仍可通过 peek_session_record 读取。打开会话时，读不到正文不能返回空历史。
        fallback = None if record and (record.get("_messages_released") or record.get("message_count")) else record
        store = self._session_store
        if not store or not history_storage.ready(store):
            return fallback
        complete = isinstance(store, SessionFullReadCapability)
        full = store.get_full_session(session_id) if complete else history_storage.read(store, session_id)
        if full is None:
            return fallback
        if not history_storage.complete(full, session_id):
            # 与记录不存在区分。导入和旧窗口写回不能据此认定该 ID 可直接新建。
            raise OSError("存储返回的会话编号或正文不完整，请稍后重试")
        if record is None:
            if complete:
                return full
            deep_read = getattr(store, "get_full_messages", None)
            if not cache_messages and self._use_sqlite and callable(deep_read):
                # 列表外的老会话沿用深读入口，保留旧版内嵌图片的落盘迁移。
                messages = deep_read(session_id)
                if messages:
                    if not history_storage.valid_messages(messages):
                        raise OSError("无法读取完整的会话消息")
                    full["messages"] = messages
                return full
            if cache_messages:
                return full
        messages = full.get("messages", [])
        load_extras = getattr(store, "load_msg_extras", None)
        extras = load_extras(session_id) if not complete and callable(load_extras) else None
        if isinstance(extras, dict) and extras:
            from ..store.session_repository import merge_extras_into

            merge_extras_into(messages, extras)
        if record is None:
            return full
        target = record if cache_messages else dict(record)
        count = full.get("message_count", len(messages))
        # 老记录没有独立预览时，正文回填也会改变列表的派生字段。
        changed = target.get("message_count", 0) != count or (messages and not target.get("preview"))
        target["messages"] = messages
        target["message_count"] = count
        target.pop("_messages_released", None)
        if cache_messages and changed:
            self._mark_cache_dirty()
        # 轻量索引的压缩状态和摘要缓存都是空占位，真正打开时跟随完整记录。
        for key in ("compaction_state", "compaction_cache", "metadata"):
            if key in full:
                target[key] = full[key]
        if target.get("system_prompt") is None:
            target["system_prompt"] = full.get("system_prompt", "")
        return target

    def get_session_messages(self, session_id: str) -> Optional[List[Dict]]:
        """根据 session_id 获取会话的消息列表

        💡 内存优化：委托 get_session_by_session_id 处理懒加载，
        避免启动时一次性反序列化所有消息。

        [I8] 双读去重：切会话路径先调 get_session_by_session_id（懒回填后
        内存记录即合并 extras 的全量消息），紧随的本次调用原实现会再走
        get_full_messages 把同一会话大 blob 完整重读解压一遍。现在优先复用
        _history_sessions 内已持有非空 messages 的记录（懒回填/本窗口保存
        写入，均为全量形态）；⚠ 只信任内存列表内的记录——
        get_session_by_session_id 的 SQLite 直查分支返回未合并 extras 的
        剥离态，不能当全量用。跨窗口一致性权衡：内存记录可能落后于他窗
        刚写入的 DB（多窗同会话并发写为边界场景），换取砍掉一整次全量 I/O。

        🛡️ 必须返回全量消息（主 blob + session_msg_extras 合并）：
        SQLite 主 blob 的历史消息已被剥离 arguments/diff/reasoning_content
        （仅 _x_idx 哨兵标记）。若把轻量列表直接塞进内存会话，用户在该
        会话继续对话后的下一次保存会经 normalize_message 给轻量消息伪造
        空 arguments={}，extract_offload_fields 视其为「无剥离字段」不产
        extras 行，而 _write_extras 全删旧行后不插回 → 历史消息参数数据
        永久丢失（症状：加载历史会话后工具完成框描述全空，重启不可逆，
        2026-09-12 根因）。调用方均为低频加载动作，全量读取无性能顾虑。
        """
        if not session_id:
            return None
        if self._use_sqlite and self._session_store and history_storage.ready(self._session_store):
            # [I8] 内存命中复用（懒回填/保存链写入的全量形态）
            messages = self.peek_session_messages(session_id)
            if messages is not None:
                return messages
            read_full = getattr(self._session_store, "get_full_messages", None)
            full = read_full(session_id) if callable(read_full) else None
            if full:
                if not history_storage.valid_messages(full):
                    raise OSError("无法读取完整的会话消息")
                return full
        session = self.get_session_by_session_id(session_id)
        if session:
            return session.get("messages", [])
        return None

    def get_session_message_window(
        self,
        session_id: str,
        *,
        before_index: int | None = None,
        limit: int = 60,
        content_limit: int = 0,
        message_around_id: str = "",
    ) -> Dict:
        """Return a bounded history page with stable absolute message indices."""
        if not session_id or limit <= 0:
            return {
                "messages": [],
                "start_index": 0,
                "end_index": 0,
                "has_more_before": False,
                "next_before_index": None,
                "message_count": 0,
                "compaction_state": {},
                "compaction_cache": {},
            }
        store = self._session_store
        with self._history_lock:
            pending = self._pending_body(session_id)
        if pending is None and isinstance(store, SessionWindowCapability):
            try:
                result = store.get_message_window(
                    session_id,
                    before_index=before_index,
                    limit=limit,
                    content_limit=content_limit,
                    message_around_id=message_around_id,
                )
                if isinstance(result, dict):
                    return result
            except Exception as exc:  # noqa: BLE001 - history navigation must degrade safely
                logger.warning(f"历史窗口读取失败 {session_id[:8]}: {exc}")
        messages = pending["messages"] if pending is not None else (self.get_session_messages(session_id) or [])
        from ..store import message_log

        if message_around_id:
            target_index, _, digest_text = message_around_id.partition(":")
            try:
                target = int(target_index)
            except ValueError:
                target = -1
            found = 0 <= target < len(messages) and message_log.digest(messages[target]).hex() == digest_text.lower()
            if not found:
                return {
                    "messages": [],
                    "start_index": 0,
                    "end_index": 0,
                    "has_more_before": False,
                    "next_before_index": None,
                    "message_count": len(messages),
                    "found": False,
                }
            start = max(0, min(target - (limit - 1) // 2, len(messages) - limit))
            before_index = min(len(messages), start + limit)
        end = len(messages) if before_index is None else min(len(messages), max(0, before_index))
        start = max(0, end - limit)
        page: List[Dict[str, Any]] = [
            {
                **message,
                "message_index": index,
                "message_id": message_log.stable_message_id(index, message_log.digest(message)),
            }
            for index, message in enumerate(messages[start:end], start)
        ]
        if content_limit > 0:
            for message in page:
                content = message.get("content")
                if isinstance(content, str) and len(content) > content_limit:
                    message["content"] = content[:content_limit]
                    message["content_truncated"] = True
        record = pending or self.get_session_by_session_id(session_id, cache_messages=False) or {}
        return {
            "messages": copy.deepcopy(page) if pending is not None else page,
            "start_index": start,
            "end_index": end,
            "has_more_before": start > 0,
            "next_before_index": start if start > 0 else None,
            "message_count": len(messages),
            "found": True,
            "compaction_state": record.get("compaction_state") or {},
            "compaction_cache": record.get("compaction_cache") or {},
        }

    def search_session_content(
        self,
        query: str,
        *,
        session_ids: Optional[List[str]] = None,
        limit: int = 100,
        page_size: int = 120,
        is_cancelled: Optional[Callable[[], bool]] = None,
    ) -> List[Dict[str, Any]]:
        """Search transcript bodies in bounded pages and return one newest hit per session.

        Queries shorter than three characters are ignored to keep interactive search
        from scanning common fragments. Each matching result includes a stable message
        locator that can be passed back to ``get_session_message_window``.
        """
        needle = str(query or "").strip().casefold()
        if len(needle) < 3 or limit <= 0 or page_size <= 0:
            return []
        if session_ids is None:
            session_ids = []
            for record in self.get_history_list(None, merge_team=True) or []:
                if record.get("session_id"):
                    session_ids.append(str(record["session_id"]))
                session_ids.extend(
                    str(member.get("session_id") or "")
                    for member in record.get("members") or []
                    if member.get("session_id")
                )

        store = self._session_store
        indexed_hits = None
        pending = set()
        if isinstance(store, SessionSearchCapability):
            with self._history_lock:
                waiting = self._failed_records.keys() | self._whole_writes.keys() | {self._pending_save_session_id}
                pending = {sid for sid in waiting if sid and self._pending_body(sid) is not None}
            # 先从索引查询中排除待写记录，旧命中不能提前耗掉 limit。
            ids = [sid for sid in session_ids if sid not in pending] if pending else session_ids
            try:
                indexed = (
                    store.search_session_content(query, session_ids=ids, limit=limit, is_cancelled=is_cancelled)
                    if ids
                    else []
                )
                if isinstance(indexed, list):
                    if not pending:
                        return indexed
                    indexed_hits = {hit["session_id"]: hit for hit in indexed}
            except Exception as exc:
                logger.warning(f"历史索引搜索失败，降级分页: {exc}")

        from ..store.session_search import make_hit

        results = []
        for sid in dict.fromkeys(session_ids):
            if not sid:
                continue
            if indexed_hits is not None and sid not in pending:
                if is_cancelled and is_cancelled():
                    return results
                if sid in indexed_hits:
                    results.append(indexed_hits[sid])
                    if len(results) >= limit:
                        return results
                continue
            before_index = None
            while True:
                if is_cancelled and is_cancelled():
                    return results
                window = self.get_session_message_window(sid, before_index=before_index, limit=page_size)
                for message in reversed(window.get("messages") or []):
                    if is_cancelled and is_cancelled():
                        return results
                    hit = make_hit(sid, message.get("message_index"), message.get("message_id"), message, needle)
                    if hit:
                        results.append(hit)
                        if len(results) >= limit:
                            return results
                        break
                else:
                    next_index = window.get("next_before_index")
                    if (
                        window.get("has_more_before")
                        and next_index
                        and (before_index is None or next_index < before_index)
                    ):
                        before_index = next_index
                        continue
                break
        return results

    def get_sessions_messages_bulk(self, session_ids: List[str]) -> Dict[str, List[Dict]]:
        """按会话读取同一版本的正文和扩展字段。缺失或读失败的会话不返回。"""
        out = {}
        ids = []
        for sid in dict.fromkeys(sid for sid in (session_ids or []) if sid):
            # 与单读相同，待重试的完整保存优先。流式会话的进度在库内，peek 会返回 None。
            cached = self.peek_session_messages(sid)
            if cached is None:
                ids.append(sid)
            else:
                try:
                    out[sid] = copy.deepcopy(cached)
                except Exception as exc:
                    logger.warning(f"[HistoryManager] 复制会话失败 {sid[:8]}: {exc}")

        store = self._session_store
        if not ids or not (self._use_sqlite and store and history_storage.ready(store)):
            return out
        if isinstance(store, SessionBulkFullReadCapability):
            try:
                if complete := store.get_full_messages_by_ids(ids):
                    # 引擎可能返回更多记录，不允许覆盖内存里尚未落盘的版本。
                    for sid in ids:
                        messages = complete.get(sid)
                        if history_storage.valid_messages(messages):
                            out[sid] = messages
                    return out
            except Exception as exc:
                logger.warning(f"[HistoryManager] 批量取会话失败，回退逐会话读取: {exc}")

        # 旧插件的 get_by_ids 可能仅含轻量消息。分两次按索引回填会拼接不同版本。
        for sid in ids:
            try:
                messages = self.get_session_messages(sid)
                if messages is not None:
                    out[sid] = messages
            except Exception as exc:
                logger.warning(f"[HistoryManager] 读取完整会话失败 {sid[:8]}: {exc}")
        return out

    def get_team_sessions_by_run_id(self, run_id: str) -> List[Dict]:
        """按团队 run_id 获取全部成员会话（轻量，不含 messages）。

        🛡️ 恢复团队会话专用：直接查 SQLite，绕开 _history_limit=500
        截断——团队会话长期运行可能被挤出内存前 500 条，若用
        get_history_list() 收集会漏成员（恢复成员不全的根因之一）。
        """
        if self._use_sqlite and self._session_store:
            return self._session_store.get_sessions_by_team_run_id(run_id)
        # 非 SQLite 模式（JSON 存储）：退化为内存列表过滤
        sessions = self.get_history_list(with_messages=False)
        return [s for s in sessions if (s.get("team_run_id") or "").strip() == run_id]

    def prune_team_member_snapshot(self, run_id: str, member_id: str) -> None:
        """既有历史快照不能让离队成员在侧栏或冷恢复时复活。"""
        if not run_id or not member_id:
            return
        self._ensure_history_loaded()
        for row in self.get_team_sessions_by_run_id(run_id) or ():
            sid = row.get("session_id")
            if not sid or sid == member_id:
                continue
            with self._edit_header(sid):
                record = self._history_by_id.get(sid, row)
                if record.get("team_run_id") != run_id:
                    continue
                raw = record.get("team_members") or ""
                try:
                    members = json.loads(raw) if raw else []
                except ValueError:
                    continue
                if not isinstance(members, list):
                    continue
                remaining = [
                    member for member in members
                    if not isinstance(member, dict) or str(member.get("window_id") or "").strip() != member_id
                ]
                if len(remaining) == len(members):
                    continue
                value = json.dumps(remaining).decode()
                if self._use_sqlite:
                    if replace := getattr(self._session_store, "replace_team_snapshot", None):
                        saved = replace(sid, run_id, raw, value)
                    else:
                        saved = history_storage.edit(self._session_store, sid, self._pending_body(sid), team_members=value)
                    if not saved:
                        raise OSError(f"无法更新成员快照: {sid[:8]}")
                record["team_members"] = value
                for pending in (self._failed_records.get(sid), self._whole_writes.get(sid)):
                    if pending is not None:
                        pending["team_members"] = value
                self._mark_cache_dirty()

    def frontend_team_restore_snapshot(self, run_id):
        """One authoritative cold-team query; discard stale members that left."""
        members = self.get_team_sessions_by_run_id(run_id) or []
        current_ids = {str(row.get("session_id") or "") for row in members}
        checked_headers = {}
        snapshots = {}
        for session in members:
            for record in parse_team_members_snapshot((session.get("team_members") or "").strip()):
                key = (record.get("agent_name") or "", record.get("window_id") or "")
                old_sid = key[1]
                if old_sid and old_sid not in current_ids:
                    if old_sid not in checked_headers:
                        checked_headers[old_sid] = self.get_session_header(old_sid, allow_full_read=False)
                    header = checked_headers[old_sid]
                    if isinstance(header, dict) and header.get("session_id") == old_sid and header.get("team_run_id") != run_id:
                        continue
                existing = snapshots.setdefault(key, dict(record))
                if not existing.get("model_profile") and record.get("model_profile"):
                    existing["model_profile"] = record["model_profile"]
        return {"members": members, "snapshots": list(snapshots.values())}

    def _lookup_team_first_question(self, run_id: str, max_len: int = 50) -> Optional[str]:
        """从落库列 first_user_msg / first_user_ts 直接求团队首问（零反序列化）。

        候选按 updated_at DESC 返回，与 get_by_team_run_id 的遍历顺序一致，从而
        复现旧实现「时间戳并列时保留首个」的语义：首个候选无条件成为 best（即使
        ts 为空），后续候选仅在 ts 非空且严格小于 best.ts 时覆盖。

        Args:
            run_id: 团队运行标识
            max_len: 预览截断长度

        Returns:
            首问预览文本；落库列缺失（未迁移 / 老数据 / 存储未就绪）时返回 None，
            调用方据此退回全量扫描路径，功能零退化。
        """
        if not (self._use_sqlite and self._session_store):
            return None
        getter = getattr(self._session_store, "get_team_first_question_candidates", None)
        if getter is None:
            return None
        candidates = getter(run_id) or []
        best: Optional[Dict] = None
        for ts, content in candidates:
            if not content:
                continue
            if best is None or (ts and (not best["ts"] or ts < best["ts"])):
                best = {"ts": ts, "content": content}
        if best is None:
            return None
        content = best["content"]
        return content[:max_len].strip() + ("..." if len(content) > max_len else "")

    def get_team_first_question(self, run_id: str, max_len: int = 50) -> str:
        """获取团队首问：该 run_id 下所有会话中时间戳最早的真实 user 消息文本。

        供团队合并条目（merge_team=True）的 preview 使用。

        🛡️ P2 修复（T2）：此前实现"先选 earliest 会话（消息最后时间最早）再在该
        会话内找首条 user"，存在顺序缺陷——若最早的会话首条消息是 TeamMail/邮件
        注入（真实首问在另一个较晚结束的成员会话里），会返回空串或邮件文本。
        改为**全局遍历**该 run 下所有会话的所有消息，取时间戳最早的真实 user
        消息（跨会话比较），保证首问不依赖"最早会话"的选型。

        跳过 _hook_event 系统消息；跳过 "📨 **来自" 开头的任务邮件文本（兼容
        旧数据无 _hook_event 标记的注入路径）；跳过空 content；content 为 list
        时用 content_to_text 转换。时间戳并列时保留首个（结果稳定可复现）。

        Args:
            run_id: 团队运行标识
            max_len: 预览截断长度

        Returns:
            首条 user 消息文本（截断后加省略号），无则空串
        """
        if not run_id:
            return ""
        # 🚀 T4 快路径（内存治理）：首问已随会话落库时直接读字符串列，零反序列化。
        # 旧路径为此反序列化该 run 下全部成员会话的完整 messages —— 实测 246 条
        # 约 285MB 常驻、放大 9.9 倍、耗时 1.0s；落库后退化为一列字符串读取。
        _quick = self._lookup_team_first_question(run_id, max_len)
        if _quick is not None:
            return _quick
        sessions = self.get_team_sessions_by_run_id(run_id)
        if not sessions:
            return ""
        # 🛡️ P2：全局遍历所有成员会话的所有消息，跨会话比较消息时间戳。
        # 不依赖"最早结束的会话"选型（该会话可能只有邮件/assistant 消息，
        # 真实首问在另一个成员的会话里）。
        best: Optional[Dict] = None  # {"ts": str, "content": str}
        for s in sessions:
            session_id = s.get("session_id", "")
            if not session_id:
                continue
            full = self.get_session_by_session_id(session_id)
            if full is None:
                continue
            for msg in full.get("messages", []):
                if msg.get("_hook_event"):
                    continue
                if msg.get("role") != "user":
                    continue
                content = msg.get("content", "")
                if isinstance(content, list):
                    content = engine_messages.content_to_text(content)
                if not content:
                    continue
                # R3 防御：跳过未打标的任务邮件注入路径（如旧记录中无 _hook_event 的
                # "📨 **来自 [...] 的任务邮件：**" 文本），确保首问取真实用户问题。
                if str(content).startswith("📨 **来自"):
                    continue
                ts = msg.get("timestamp") or ""
                if best is None or (ts and (not best["ts"] or ts < best["ts"])):
                    best = {"ts": ts, "content": content}
                # 时间戳并列（ts == best["ts"]）或 best 已更新：保留首个，不覆盖
        if best is None:
            return ""
        content = best["content"]
        return content[:max_len].strip() + ("..." if len(content) > max_len else "")

    def _resolve_existing_system_prompt(self, existing: Dict) -> str:
        """取会话既有 system_prompt；未加载（哨兵 None）时回查 SQLite。

        背景：轻量列表不再 SELECT system_prompt，内存里的值为 None。
        若 update_session 直接拿 None 当空串写回，会把 DB 中真实的
        system_prompt 清空 —— 故此处必须回查兜底。
        """
        val = existing.get("system_prompt")
        if val is not None:
            return val
        sid = existing.get("session_id") or ""
        if not sid or not self._session_store or not history_storage.ready(self._session_store):
            return ""
        try:
            repo = getattr(self._session_store, "_session_repo", None)
            if repo is not None and hasattr(repo, "get_system_prompt"):
                return repo.get_system_prompt(sid)
        except Exception as e:
            logger.warning(f"[HistoryManager] system_prompt 回查失败 {sid}: {e}")
        return ""

    def update_session(
        self,
        index: int,
        messages: List[Dict],
        compaction_state: Dict = None,
        compaction_cache: Dict = None,
        system_prompt: str = None,
        project: str = None,
        worktree_path: str = None,
        last_api_prompt_tokens: Optional[int] = None,
        last_api_message_count: Optional[int] = None,
        last_api_prompt_from_usage: Optional[bool] = None,
        token_calibration: Optional[float] = None,
        token_calibration_model: Optional[str] = None,
        team_run_id: str = None,
        team_name: str = None,
        agent_name: str = None,
        team_members: str = None,
        metadata: Dict = None,
    ):
        """更新会话（index 兼容入口）。

        ⚠️ index 只用来取一次目标 session_id，真正的替换由
        ``update_session_by_id`` 在结构锁内按 session_id 重新定位。
        HistoryManager 是全局单例：多标签页关窗时，各窗口的后台 finalize
        线程与主线程会并发 pop/insert ``_history_sessions``，调用方算出的
        index 在到达这里时可能已经指向别的会话（2026-11-27 实机事故：
        消石灰会话内容被写进「欢迎卡片插件评估」记录，标题保留内容串台）。
        新代码请直接调 ``update_session_by_id``。
        """
        self._ensure_history_loaded()
        with self._history_lock:
            if not (0 <= index < len(self._history_sessions)):
                return
            session_id = self._history_sessions[index].get("session_id")
        if not session_id:
            return
        self.update_session_by_id(
            session_id,
            messages,
            compaction_state=compaction_state,
            compaction_cache=compaction_cache,
            system_prompt=system_prompt,
            project=project,
            worktree_path=worktree_path,
            last_api_prompt_tokens=last_api_prompt_tokens,
            last_api_message_count=last_api_message_count,
            last_api_prompt_from_usage=last_api_prompt_from_usage,
            token_calibration=token_calibration,
            token_calibration_model=token_calibration_model,
            team_run_id=team_run_id,
            team_name=team_name,
            agent_name=agent_name,
            team_members=team_members,
            metadata=metadata,
        )

    def update_session_by_id(
        self,
        session_id: str,
        messages: List[Dict],
        compaction_state: Dict = None,
        compaction_cache: Dict = None,
        system_prompt: str = None,
        project: str = None,
        worktree_path: str = None,
        last_api_prompt_tokens: Optional[int] = None,
        last_api_message_count: Optional[int] = None,
        last_api_prompt_from_usage: Optional[bool] = None,
        token_calibration: Optional[float] = None,
        token_calibration_model: Optional[str] = None,
        team_run_id: str = None,
        team_name: str = None,
        agent_name: str = None,
        team_members: str = None,
        metadata: Dict = None,
        *,
        _frontend_write: bool = False,
    ) -> bool:
        """按 session_id 更新会话（并发安全的唯一写入口，命中返回 True）。

        team_run_id/team_name/agent_name/team_members 为 None 时保留现有值
        （最小侵入，不传则不触碰团队元数据），传入非 None 才更新——避免
        update 链路把团队会话的元数据覆盖成空。

        last_api_* / token_calibration* 同为「None → 保留现值」语义：update 是
        每轮消息都跑的高频路径，不带这些字段时必须沿用，否则 API 返回的精确
        上下文占用会在第一轮保存后即被清零。
        """
        if not session_id or self.is_archiving(session_id):
            return False
        self._ensure_history_loaded()
        # 1) 锁内取目标记录引用。只读其元数据（title/project/team_*），
        #    构造期间即使主线程把它替换掉，旧 dict 内容也不会被改写。
        with self._history_lock:
            existing = self._history_by_id.get(session_id)
        if existing is None and self._use_sqlite and getattr(self._snapshot_state()[2], "turn", None) is None:
            # 另一进程可能刚写入首条消息。先核对数据库版本，再决定是否确实没有该会话。
            self._reload_if_db_changed()
            with self._history_lock:
                existing = self._history_by_id.get(session_id)
        if existing is None:
            return False

        merged_messages = merge_session_messages(messages)
        # 🛡️ 落地前清理孤立 tool_calls，保证下一轮加载时消息天然干净
        merged_messages = _clean_orphan_tool_calls(merged_messages)
        _usage = self._resolve_api_usage_fields(
            {
                "last_api_prompt_tokens": last_api_prompt_tokens,
                "last_api_message_count": last_api_message_count,
                "last_api_prompt_from_usage": last_api_prompt_from_usage,
                "token_calibration": token_calibration,
                "token_calibration_model": token_calibration_model,
            },
            existing,
        )
        updated = self._build_session_record(
            merged_messages,
            title=existing.get("title"),
            session_id=session_id,
            compaction_state=(
                compaction_state if compaction_state is not None else existing.get("compaction_state", {})
            ),
            compaction_cache=(
                compaction_cache if compaction_cache is not None else existing.get("compaction_cache", {})
            ),
            system_prompt=(
                system_prompt if system_prompt is not None else self._resolve_existing_system_prompt(existing)
            ),
            project=project if project is not None else existing.get("project", "默认项目"),
            worktree_path=worktree_path if worktree_path is not None else existing.get("worktree_path", ""),
            **_usage,
            team_run_id=team_run_id if team_run_id is not None else existing.get("team_run_id", ""),
            team_name=team_name if team_name is not None else existing.get("team_name", ""),
            agent_name=agent_name if agent_name is not None else existing.get("agent_name", ""),
            team_members=team_members if team_members is not None else existing.get("team_members", ""),
            pinned=existing.get("pinned", False),
            metadata=metadata if metadata is not None else dict(existing.get("metadata") or {}),
            context_usage_hint=existing.get("context_usage", 0),
        )
        updated["user_edited_title"] = bool(existing.get("user_edited_title"))
        # 2) 锁内按 id 重新定位并替换（移动到列表头，保持与 SQLite
        #    ORDER BY updated_at DESC 一致）。期间不会有别的线程插入导致错位。
        with self._history_lock:
            if self._history_by_id.get(session_id) is not existing:
                raise OSError("构建快照期间会话已改变，拒绝覆盖")
            if _frontend_write:
                self._check_frontend_write(session_id, updated)
            self._invalidate_snapshot(session_id, frontend_write=_frontend_write)
            index = self.find_index_by_session_id(session_id)
            if index is not None:
                s = self._history_sessions[index]
                # 构建期间标题可能被并发更新（异步标题提交 / 重命名）：
                # 以列表里当前记录的标题为准，别用构建时的旧快照覆盖新标题。
                if "title" in s:
                    updated["title"] = s.get("title")
                updated["user_edited_title"] = bool(s.get("user_edited_title"))
                updated["pinned"] = bool(s.get("pinned"))
                if project is None:
                    updated["project"] = s.get("project", "默认项目")
                self._history_sessions.pop(index)
            # 未命中（构造期间被移除）时写回内存，避免静默丢失；命中时移动到列表头
            # 以保持与 SQLite ORDER BY updated_at DESC 一致。
            self._history_sessions.insert(0, updated)
            self._history_by_id[session_id] = updated
            self._refresh_cached_session(updated, session_id if index is not None else None, moved=True)
            if self.writes_message_log:
                updated["_inherit_columns"] = ["pinned", "project"] if project is None else ["pinned"]
                self._schedule_save(session_id, previous=existing)
            else:
                self._schedule_save(session_id)
        return True

    def save_cleared_session(
        self,
        session_id: str,
        compaction_state: Dict = None,
        compaction_cache: Dict = None,
        **api_usage_kwargs,
    ) -> bool:
        """显式清空会话后**立即**把空消息列表落库。

        为什么必须独立入口（不复用 update_session + 延迟保存链）：

        1. **必须允许写空**。`_do_save` / `flush_async` 有一条空消息守卫，
           目的是拦截「内存已释放、无数据可写」的记录覆盖 DB 全量消息。
           `update_session` 走的是延迟保存链，清空会被这条守卫吞掉 →
           清空只在内存生效、DB 保留旧消息、任何重载都把旧消息读回
           （`/compact --clear` 清不掉的根因）。本方法直连 session_store，
           与守卫解耦。
        2. **必须同步**。清空是「用户明确要求的结果状态」，延迟 1s 会出现
           窗口期：会话被重载 → 从 SQLite 读回旧消息 → 刚清掉的消息复活。
           这里同步写盘 + 穿透提交，写完成后再返回。
        3. 空列表的内容指纹是 (0, 0)，与「上次落库也是空」相同时会命中
           SessionRepository 的去重短路 —— 那正是我们要的幂等行为。

        Args:
            session_id: 目标会话 ID（必须已在 _history_sessions 中）
            compaction_state / compaction_cache: 压缩状态，None → 保留现值
            api_usage_kwargs: last_api_* 等 API 权威占用字段（None → 保留现值）

        Returns:
            是否写库成功（未启用 SQLite / 会话不在内存 → False）
        """
        if not (self._use_sqlite and self._session_store):
            return False
        if not session_id:
            return False
        with self._history_lock:
            existing = self._history_by_id.get(session_id)
        if existing is None:
            logger.warning(f"[HistoryManager] 清空会话不在内存记录中，跳过落库: {session_id[:8]}...")
            return False
        _usage = self._resolve_api_usage_fields(
            {
                "last_api_prompt_tokens": api_usage_kwargs.get("last_api_prompt_tokens"),
                "last_api_message_count": api_usage_kwargs.get("last_api_message_count"),
                "last_api_prompt_from_usage": api_usage_kwargs.get("last_api_prompt_from_usage"),
                "token_calibration": api_usage_kwargs.get("token_calibration"),
                "token_calibration_model": api_usage_kwargs.get("token_calibration_model"),
            },
            existing,
        )
        cleared = self._build_session_record(
            [],
            title=existing.get("title"),
            session_id=session_id,
            compaction_state=(
                compaction_state if compaction_state is not None else existing.get("compaction_state", {})
            ),
            compaction_cache=(
                compaction_cache if compaction_cache is not None else existing.get("compaction_cache", {})
            ),
            system_prompt=self._resolve_existing_system_prompt(existing),
            project=existing.get("project", "默认项目"),
            worktree_path=existing.get("worktree_path", ""),
            **_usage,
            team_run_id=existing.get("team_run_id", ""),
            team_name=existing.get("team_name", ""),
            agent_name=existing.get("agent_name", ""),
            team_members=existing.get("team_members", ""),
            pinned=existing.get("pinned", False),
            metadata=dict(existing.get("metadata") or {}),
        )
        with self._history_lock:
            if self._history_by_id.get(session_id) is not existing:
                return False
            index = self.find_index_by_session_id(session_id)
            if index is not None:
                self._history_sessions.pop(index)
            self._invalidate_snapshot(session_id)
            self._history_sessions.insert(0, cleared)
            self._history_by_id[session_id] = cleared
            self._mark_cache_dirty()
            if self.writes_message_log:
                try:
                    cleared["_inherit_columns"] = ["pinned", "project"]
                    self._schedule_save(session_id, previous=existing)
                    return True
                except OSError:
                    return False

            if self._pending_save_session_id == session_id:
                self._cancel_save_timer()
            try:
                self._save_whole_record(session_id, cleared, synchronous=True, closing=True)
            except Exception:
                return False
            return True

    @property
    def writes_message_log(self) -> bool:
        return self._use_sqlite and isinstance(self._session_store, SessionStreamCapability)

    @cached_property
    def _turn_versions(self) -> WeakValueDictionary[str, _TurnVersion]:
        # 只有尚存的 runner 或排队中的快照持有强引用。
        return WeakValueDictionary()

    def begin_turn_write(self, sid: str):
        """让本轮的工具、片段和异步收尾使用同一个正文版本，不能重新认领被替换的会话。"""
        store = self._session_store
        if store is None or not self.writes_message_log or getattr(store, "supports_stream_version", False) is not True:
            return None
        self._ensure_history_loaded()
        with self._history_lock:
            record = self._failed_records.get(sid) or self._history_by_id.get(sid)
            if record is None:
                # 不在轻量列表的旧会话也要以提问时的版本为准。新会话保持仅创建语义。
                record = store.get_session_header(sid)
            turn = _TurnVersion((record or {}).get("content_version"))
            self._turn_versions[sid] = turn

        def write(callback, *args, **kwargs):
            with self._history_lock:
                if self._turn_versions.get(sid) is not turn:
                    return False
                state = self._snapshot_state()[2]
                previous = getattr(state, "turn", None)
                state.turn = turn
                try:
                    return callback(*args, **kwargs)
                finally:
                    state.turn = previous

        return write

    @cached_property
    def _stream_versions(self) -> dict[str, str | None]:
        # 热更新前创建的历史管理器也可能有未交付的片段。只从原内存快照恢复归属，
        # 重试时不能绑定数据库中刚被其他写入方替换的新正文。
        if getattr(self._session_store, "supports_stream_version", False) is not True:
            return {}
        return {
            sid: (self._failed_records.get(sid) or self._history_by_id.get(sid) or {}).get("content_version")
            for sid in self._streaming_ids
        }

    def _forget_writes(self, session_id: str):
        self._invalidate_snapshot(session_id)
        self._turn_versions.pop(session_id, None)
        self._streaming_ids.discard(session_id)
        self._stream_versions.pop(session_id, None)
        self._failed_records.pop(session_id, None)
        self._failed_parts.pop(session_id, None)

    def _retry_later(self):
        if self._retry_timer is None:
            self._retry_timer = threading.Timer(1.0, self._retry_failed_writes)
            self._retry_timer.daemon = True
            self._retry_timer.start()

    def _retry_failed_writes(self):
        with self._history_lock:
            self._retry_timer = None
            for sid in self._failed_records.keys() | self._failed_parts.keys():
                self._commit_pending(sid)

    def _commit_pending(self, sid: str, *, schedule_retry: bool = True, report_conflict: bool = False) -> bool:
        """调用方持历史锁。失败的片段在同会话内严格按接收顺序重试。"""
        record = self._failed_records.get(sid)
        try:
            if record is not None:
                fields = ("title", "user_edited_title", "project", "pinned")
                before = tuple(record.get(key) for key in fields)
                if not self._session_store.save_session(record):
                    raise OSError("会话更新未提交")
                self._failed_records.pop(sid)
                record.pop("_expected_content_version", None)
                record.pop("_frontend_write", None)
                record.pop("_inherit_columns", None)
                cached = self._history_by_id.get(sid)
                if cached is not None and "content_version" in record:
                    # 重试使用独立副本，下一次正常保存必须使用重试提交后的版本。
                    if cached is not record:
                        for key in ("content_version", "title", "user_edited_title", "project", "pinned"):
                            cached[key] = record[key]
                        cached.pop("_expected_content_version", None)
                        cached.pop("_frontend_write", None)
                        cached.pop("_inherit_columns", None)
                    if cached is not record or before != tuple(record[key] for key in fields):
                        self._mark_cache_dirty()
                if (turn := self._turn_versions.get(sid)) is not None:
                    turn.value = record["content_version"]
                if record.pop("_has_stream_parts", False):
                    # 插话变更随版本迁移了片段。即使是重启后第一次写入，内存正文也仍缺少回复。
                    self._streaming_ids.add(sid)
                    self._stream_versions[sid] = record["content_version"]
                elif sid not in self._failed_parts:
                    self._streaming_ids.discard(sid)
                    if record.get("messages") == [] and "content_version" in record:
                        # 清空与正常结算不同，迟到的旧片段不能把空会话重新写活。
                        self._stream_versions[sid] = None
                    else:
                        self._stream_versions.pop(sid, None)
                elif sid in self._stream_versions:
                    # 仅当前写入方已通过版本校验的同轮插话变更可迁移待写队列。
                    self._stream_versions[sid] = record["content_version"]
                self._refresh_db_signature()
            pieces = self._failed_parts.get(sid)
            if pieces:
                # 成功时整队释放，部分失败只移除已确认的前缀，避免逐片搬移队列。
                committed = 0
                guard = ()
                if sid in self._stream_versions:
                    version = self._stream_versions[sid]
                    if version is None:
                        raise SessionWriteConflict(f"会话 {sid} 已无原始正文，停止写入旧回复片段")
                    guard = (version,)
                try:
                    for part in pieces:
                        append = self._session_store.append_stream_part
                        if len(part) == 5:
                            append = self._session_store.replace_stream_tail
                        if not append(sid, *part, *guard):
                            raise OSError("流式片段未提交")
                        committed += 1
                finally:
                    if committed < len(pieces):
                        del pieces[:committed]
            self._failed_parts.pop(sid, None)
            return True
        except SessionWriteConflict as exc:
            # 版本冲突不能当作磁盘故障反复重试，更不能在退出补交中重新创建已删除的记录。
            if isinstance(exc, FrontendWriteConflict):
                # 事务内正文版本仍匹配，只有这次旧窗口写入过时。保留后台快照及同轮片段的版本。
                self._failed_records.pop(sid, None)
                if schedule_retry and sid in self._failed_parts:
                    self._retry_later()
            else:
                stale_stream = sid in self._stream_versions
                self._forget_writes(sid)
                if stale_stream:
                    # 当前 worker 可能仍在投递，直至新的正文成功提交前拒绝其后续片段。
                    self._stream_versions[sid] = None
            self._history_sessions = [row for row in self._history_sessions if row.get("session_id") != sid]
            self._db_signature_stored = None
            self._mark_cache_dirty()
            logger.warning(f"[HistoryManager] {exc}")
            if report_conflict:
                raise
            return False
        except Exception as exc:
            logger.error(f"[HistoryManager] 保存失败，已按会话排队重试 {sid}: {exc}")
            if schedule_retry:
                self._retry_later()
            return False

    def append_stream_part(self, sid: str, field: str, piece: str, model: str, config: str, *, replace_tail=None) -> bool:
        with self._history_lock:
            if getattr(self._session_store, "supports_stream_version", False) is True:
                if sid in self._failed_records and self._failed_records[sid].get("messages") == []:
                    return False
                turn = self._turn_versions.get(sid)
                if turn is not None and getattr(self._snapshot_state()[2], "turn", None) is turn:
                    self._stream_versions[sid] = turn.value
                elif sid not in self._stream_versions:
                    record = self._failed_records.get(sid) or self._history_by_id.get(sid)
                    if record is None:
                        record = self._session_store.get_session_header(sid)
                    self._stream_versions[sid] = (record or {}).get("content_version")
                if self._stream_versions[sid] is None and sid not in self._failed_records:
                    return False
            self._streaming_ids.add(sid)
            part = (field, piece, model, config)
            if replace_tail and callable(getattr(self._session_store, "replace_stream_tail", None)):
                part = (*part, replace_tail)
            self._failed_parts.setdefault(sid, []).append(part)
            return self._commit_pending(sid)

    @staticmethod
    def _preserves_stream_parts(previous, current):
        """仅待消费插话增减或正文不变时，尚未落库的回复片段仍归属于本轮。"""
        if previous is None or previous.get("_messages_released"):
            return False
        old, new = previous.get("messages", []), current.get("messages", [])
        common = min(len(old), len(new))
        start = next((i for i in range(common) if old[i] != new[i]), common)
        suffix = 0
        while suffix < common - start and old[-1 - suffix] == new[-1 - suffix]:
            suffix += 1
        removed, added = old[start : len(old) - suffix], new[start : len(new) - suffix]
        # 变化区间可能同时有删除和新增。和落盘日志一样，只比较已消费的正式消息。
        return [m for m in removed if m.get("_interject_pending") is not True] == [
            m for m in added if m.get("_interject_pending") is not True
        ]

    def _released_stream_baseline(self, sid: str):
        """列表只剩摘要时，按数据库中的正式消息判断是否仅变更了待处理插话。"""
        load = getattr(self._session_store, "get_full_session", None)
        saved = load(sid) if callable(load) else None
        if not isinstance(saved, dict) or not isinstance(saved.get("messages"), list):
            return None
        old = saved["messages"]
        # 当前流式预览来自片段表，不属于原版本的正式消息。
        if sid in self._streaming_ids and old and old[-1].get("_partial"):
            old = old[:-1]
        return {"messages": old}

    def _schedule_save(self, session_id: str = None, *, previous=None):
        """按会话提交当前变更。只为旧存储插件保留延迟调度。"""
        if not session_id:
            return

        if self.writes_message_log:
            with self._history_lock:
                record = self._history_by_id.get(session_id)
                if record is None or record.get("_messages_released"):
                    return
                turn = self._turn_versions.get(session_id)
                owned = turn is not None and getattr(self._snapshot_state()[2], "turn", None) is turn
                baseline = previous
                if turn is not None and not owned and previous and not previous.get("messages") and record["messages"]:
                    baseline = self._released_stream_baseline(session_id)
                # 已完成的回复会替代旧片段；待消费插话和仅元数据保存并未产生完整回复。
                # 已提交的片段由消息日志随版本迁移，未提交的片段也必须按原顺序补交。
                if session_id in self._failed_parts and not self._preserves_stream_parts(baseline, record):
                    self._failed_parts.pop(session_id, None)
                # None 表示仅创建。空字符串是升级前已存在的旧会话版本。
                if previous is not None and "content_version" in previous:
                    record["content_version"] = previous["content_version"]
                if not previous or "content_version" in record or "_expected_content_version" in previous:
                    # 首次创建尚在重试时，后续编辑也必须保持仅创建语义。
                    record["_expected_content_version"] = record.get("content_version")
                if turn is not None:
                    if owned:
                        # 即使列表刚从别的进程刷新，也只允许替换本轮最后一次成功写入的版本。
                        record["_expected_content_version"] = turn.value
                    elif (
                        not previous
                        or not record["messages"]
                        or previous.get("content_version") != turn.value
                        or not self._preserves_stream_parts(baseline, record)
                    ):
                        self._turn_versions.pop(session_id, None)
                self._failed_records[session_id] = record
                if not self._commit_pending(session_id, report_conflict=True):
                    if session_id in self._streaming_ids and not self._preserves_stream_parts(baseline, record):
                        # 完整回复已到达，重试期间不能把磁盘上的半截回复展示成最新版本。
                        self._streaming_ids.discard(session_id)
                    self._failed_records[session_id] = copy.deepcopy(record)
                    raise OSError(f"会话 {session_id} 未能写入磁盘，正在重试")
            return

        with self._history_lock:
            if self._pending_save_session_id == session_id and self._save_timer is not None:
                return
            if self._pending_save_session_id and self._pending_save_session_id != session_id:
                self._do_save()
            self._pending_save_session_id = session_id
            self._start_save_timer()

    def _cancel_save_timer(self) -> None:
        timer, self._save_timer = self._save_timer, None
        if timer is not None:
            timer.cancel()

    def _start_save_timer(self) -> None:
        """合并同一保存窗口内的请求。后台写入由下一次调度或 flush 消费。"""
        if self._save_timer is None and threading.current_thread() is threading.main_thread():
            self._save_timer = dispatch.call_later(self._save_delay_ms, self._do_save)

    def _do_save(self, synchronous: bool = False, *, closing: bool = False):
        """领取防抖窗口的记录。流式日志引擎正常写入不走此兼容路径。"""
        with self._history_lock:
            self._cancel_save_timer()
            sid = self._pending_save_session_id
            if not sid or not (self._use_sqlite and self._session_store):
                self._pending_save_session_id = None
                return
            target = self._history_by_id.get(sid)
            if target is None or (not target.get("messages") and target.get("_messages_released")):
                # 界面可以在后台写入期间释放消息。重试必须保留原副本，不能写回空占位。
                target = self._failed_records.get(sid)
            if target is None:
                self._pending_save_session_id = None
                return
            self._save_whole_record(sid, target, synchronous=synchronous, closing=closing)

    @cached_property
    def _whole_writes(self) -> dict[str, dict]:
        """每个会话只登记最后一次领取的快照，完成或移交重试后释放。"""
        return {}

    def _save_whole_record(self, sid, record, *, synchronous, closing):
        """调用方持历史锁。定时、关窗、清空与同步保存共用同一写入顺序。"""
        store = self._session_store
        # 复制失败时不消费 pending。存储插件可能原地改写正文和元数据。
        snapshot = copy.deepcopy(record)
        if self._pending_save_session_id == sid:
            self._pending_save_session_id = None
        self._failed_records.pop(sid, None)
        with self._save_cond:
            self._whole_writes[sid] = snapshot
            self._register_inflight_save()

        def finish(saved):
            # 写锁必须先释放，不能在持写锁时反向等待界面线程持有的历史锁。
            try:
                with self._history_lock, self._save_cond:
                    if self._whole_writes.get(sid) is snapshot:
                        del self._whole_writes[sid]
                        if not saved:
                            self._failed_records[sid] = snapshot
                            if self._pending_save_session_id is None:
                                self._pending_save_session_id = sid
            finally:
                self._finish_inflight_save()

        def write():
            saved = False
            try:
                with self._save_write_lock:
                    attempts = 1 if synchronous else 3
                    for attempt in range(attempts):
                        with self._save_cond:
                            if self._whole_writes.get(sid) is not snapshot:
                                return
                        try:
                            # 失败前可能已经改写了输入，重试仍从领取时的完整版本开始。
                            if not history_storage.save(store, copy.deepcopy(snapshot)):
                                raise OSError("会话未提交")
                            if closing:
                                db = getattr(store, "_db", None)
                                if db is not None and getattr(db, "is_connected", False) and not db.flush():
                                    raise OSError("会话事务未提交")
                            saved = True
                            break
                        except Exception:
                            if attempt + 1 == attempts:
                                raise
                            time.sleep(0.05 * (attempt + 1))
                self._refresh_db_signature()
            except Exception as exc:
                logger.error(f"[HistoryManager] 保存会话 {sid[:8]} 失败，保留副本供重试: {exc}")
                if synchronous:
                    raise
            finally:
                finish(saved)

        if synchronous:
            write()
            return
        try:
            # 关窗后不一定还有别的保存点，显式使用非 daemon 线程等待最后一次提交。
            name = "history-flush-async" if closing else "history-save"
            threading.Thread(target=write, name=name, daemon=not closing).start()
        except Exception:
            finish(False)
            raise

    def _refresh_db_signature(self):
        """写库后刷新变更签名（原 _do_save 尾部逻辑抽出，同步/后台路径共用）"""
        try:
            if self._use_sqlite and self._session_store is not None:
                current = self._db_signature()
                previous = self._db_signature_stored
                # SQLite 签名第三项才是本连接计数。不能用本地写入确认尚未读取的外部变更。
                if previous is None and self._history_loaded:
                    return
                if current and previous and len(current) == len(previous) == 3 and current[:2] != previous[:2]:
                    return
                self._db_signature_stored = current
        except Exception:
            pass

    # ── 在飞写盘登记（关闭「pending 已清空但线程还没写完」的丢失缺口）──

    def _register_inflight_save(self) -> None:
        """线程启动前登记：必须早于 Thread.start() 调用，否则 flush 可能在
        线程真正开始前就判定「没有在飞写」而放行退出。"""
        with self._save_cond:
            self._save_inflight += 1

    def _finish_inflight_save(self) -> None:
        """写线程收尾（含异常/早退路径）：注销并唤醒等待者。"""
        with self._save_cond:
            if self._save_inflight > 0:
                self._save_inflight -= 1
            self._save_cond.notify_all()

    def _wait_inflight_saves(self, timeout: float = 2.0) -> bool:
        """等待所有已交给后台线程的写盘结束（返回 False = 超时）。

        为什么需要：_do_save / flush_async 都在**起线程之前**就把
        _pending_save_session_id 置 None，flush() 只看 pending 会判定「无事可做」
        直接跳过 → 进程退出时 daemon 写线程被静默杀掉，最后一次保存丢失。
        本方法补上「等已交出去的写」这一环，flush() 之后才能安全地穿透提交。

        [I1] 超时 5s→2s：本方法在调用线程同步等待（含主线程停止路径），
        5s 上限意味着最坏卡 UI 一拍 5 秒；大会话写盘常态 700ms 级、带 3 次
        重试也在 2s 内可完成，2s 足够覆盖正常在飞写。超时仍走 ERROR 告警
        （下方日志），退出链后续由 DatabaseManager.close 的 flush 兜底。
        """
        deadline = time.monotonic() + timeout
        with self._save_cond:
            while self._save_inflight > 0:
                remain = deadline - time.monotonic()
                if remain <= 0:
                    logger.error(
                        f"[HistoryManager] 等待在飞写盘超时（{timeout}s），"
                        f"仍有 {self._save_inflight} 个写线程未完成"
                    )
                    return False
                self._save_cond.wait(remain)
        return True

    def pending_for_exit(self, store):
        """仅允许默认存储取走自己的失败队列，不混入其他存储插件的数据。"""
        if getattr(self._session_store, "store", self._session_store) is not store:
            return {}
        with self._history_lock:
            return {
                sid: (
                    record.copy() if (record := self._failed_records.get(sid)) is not None else None,
                    list(self._failed_parts.get(sid, ())),
                    self._stream_versions.get(sid),
                    store.pending_version(sid),
                )
                for sid in self._failed_records.keys() | self._failed_parts.keys()
            }

    def flush_for_exit(self) -> bool:
        """等后台快照写完，再按会话顺序补交之前未成功的消息和流式片段。"""
        self._cancel_save_timer()
        if not self._wait_inflight_saves():
            return False
        if not self.writes_message_log:
            return self._flush_whole_records()
        with self._history_lock:
            if self._retry_timer is not None:
                self._retry_timer.cancel()
                self._retry_timer = None
            for sid in self._failed_records.keys() | self._failed_parts.keys():
                self._commit_pending(sid, schedule_retry=False)
            return not (self._failed_records or self._failed_parts or self._pending_save_session_id)

    def _flush_whole_records(self) -> bool:
        """逐条提交整段存储的失败副本，一个会话不可写不能阻止其他会话落盘。"""
        with self._history_lock:
            ids = set(self._failed_records)
            if self._pending_save_session_id:
                ids.discard(self._pending_save_session_id)
                try:
                    self._do_save(synchronous=True, closing=True)
                except Exception:
                    logger.exception("[HistoryManager] 同步保存失败")
            for sid in ids:
                try:
                    self._save_whole_record(sid, self._failed_records[sid], synchronous=True, closing=True)
                except Exception:
                    continue  # 写入路径已保留副本并记录错误
            return not (self._failed_records or self._pending_save_session_id or self._whole_writes)

    def flush(self):
        """立即持久化所有待保存的会话（同步写入 SQLite）

        在应用退出或关键保存点后调用，确保数据不丢失。

        🛡️ P4（T4-TOP6）：db_manager 写路径改为延迟提交后，_do_save 写入的
        SQL 只是执行未提交；本方法必须穿透到 DatabaseManager.flush() 同步
        提交挂起事务，否则 flush 语义失效（退出路径丢数据）。调用方
        （main_widget.py 退出/保存点）行为不变。
        """
        if self._failed_records and not self.writes_message_log:
            if not self._wait_inflight_saves() or not self._flush_whole_records():
                raise OSError("部分会话尚未提交")
        elif self._save_timer is not None or self._pending_save_session_id:
            # synchronous=True：退出/关键保存点必须写完成再返回（daemon 后台写
            # 线程会随进程退出被杀，不能用于本语义）
            self._do_save(synchronous=True)
        # 🛡️ 关键：等「已交给后台线程但还没写完」的写盘结束。_do_save / flush_async
        # 都在起线程前就把 pending 置 None，只看 pending 会判定空转直接返回，
        # 随后进程退出把 daemon 写线程杀掉 = 最后一次保存静默丢失。
        if self._wait_inflight_saves() and self._failed_records and not self.writes_message_log:
            if not self._flush_whole_records():
                raise OSError("部分会话尚未提交")
        # 穿透到 db 层：同步提交 SQLite 挂起事务（攒批窗口内的写立即落盘）
        # 🛡️ P4-C1-Y1（devil-advocate 复核）：flush 失败透传 error 日志
        # （退出链经本方法最终落 db.close()，由 close 的失败保留逻辑兜底）。
        try:
            store = self._session_store
            db = getattr(store, "_db", None) if store is not None else None
            if db is not None and getattr(db, "is_connected", False):
                if not db.flush():
                    logger.error(
                        f"[HistoryManager] flush 穿透失败：SQLite 挂起事务未落盘 "
                        f"(pending_save={self._pending_save_session_id})"
                    )
        except Exception as e:
            logger.error(f"[HistoryManager] flush 穿透异常: {e}")

    def flush_pending_async(self):
        sid = self._pending_save_session_id
        self.flush_async()
        return sid

    def flush_async(self):
        """切换会话或关窗时捕获独立副本，在非 daemon 写线程内完成事务提交。"""
        self._do_save(closing=True)

    def _extract_last_message_time(self, messages: List[Dict]) -> str:
        for msg in reversed(messages or []):
            timestamp = msg.get("timestamp")
            if timestamp:
                return timestamp
        return "未知"

    def _ensure_message_timestamps(self, messages: List[Dict], fallback_ts: str) -> List[Dict]:
        """确保所有消息都有时间戳，缺失时用 fallback_ts 填充。

        优化：所有消息已有有效时间戳时直接返回原列表（避免 O(n) dict 拷贝）。
        """
        if not messages:
            return messages

        # 快速路径：所有消息已有有效时间戳
        all_have_ts = True
        last_seen_ts = fallback_ts
        for msg in messages:
            if not isinstance(msg, dict):
                all_have_ts = False
                break
            ts = msg.get("timestamp")
            if ts:
                last_seen_ts = ts
            else:
                all_have_ts = False
                break

        if all_have_ts:
            return messages

        # 慢路径：需要填充缺失的时间戳
        normalized: List[Dict] = []
        for msg in messages or []:
            if not isinstance(msg, dict):
                continue
            copied = dict(msg)
            timestamp = copied.get("timestamp") or last_seen_ts
            if timestamp:
                copied["timestamp"] = timestamp
                last_seen_ts = timestamp
            normalized.append(copied)
        return normalized


    def get_total_storage_size(self) -> int:
        """返回当前会话数据库主文件的字节数。内存模式或文件不可用时为零。"""
        if not self._use_sqlite or self._session_store is None:
            return 0
        filename = getattr(self._session_store, "_db_path", None)
        try:
            db_path = Path(filename) if filename else base_paths.get_app_data_dir() / "sessions.db"
            return db_path.stat().st_size
        except OSError:
            return 0


    # ============================================================
    # 项目归档导出/导入（ZIP 压缩包）
    # ============================================================

    def export_project_archive(
        self, project_name: str, root_dir: str = "", output_path: str = "", *, with_summary=False
    ) -> str | dict | None:
        """将项目完整导出为 ZIP 压缩包

        包含：
        - 项目所有会话的 JSON 文件（`sessions/` 目录）
        - Git 仓库信息（`git_info.json`）
        - Git 跟踪的文件快照（`git_files/` 目录，仅当 root_dir 为 git 仓库时）

        Args:
            project_name: 项目名
            root_dir: 项目根目录（用于获取 git 仓库信息）
            output_path: 导出目标路径（空则写到默认 share/projects 目录）

        Returns:
            默认返回 ZIP 文件路径，with_summary=True 时返回含路径和跳过原因的清单，失败返回 None
        """
        # 确保会话已加载
        self._ensure_history_loaded()

        # 获取项目下所有会话（轻量列表）
        sessions_light = self._project_records(project_name)
        if not sessions_light:
            logger.warning(f"[HistoryManager] 项目「{project_name}」无会话，无法导出")
            return None

        # 🚀 T4：不再先把整个项目的完整会话攒进内存。
        # 旧实现此处对每条会话调 get_session_by_session_id()，会把完整 messages
        # 回填进 _history_sessions（无淘汰常驻），且 sessions 列表本身也持有全部
        # 完整消息 —— 导出 1283 条会话的项目实测 1035 MB。改为在写 ZIP 的循环里
        # 逐条直查 SQLite、写完即弃（见下方流式写入），峰值降到单条会话。

        # 目标路径：调用方指定（保存对话框）优先，否则落到默认 share/projects
        if output_path:
            zip_path = Path(output_path)
            zip_path.parent.mkdir(parents=True, exist_ok=True)
        else:
            safe_name = sanitize_filename(project_name[:50])
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            zip_filename = f"{safe_name}_{timestamp}.drifox_project"
            zip_dir = base_paths.get_app_data_dir() / "share" / "projects"
            zip_dir.mkdir(parents=True, exist_ok=True)
            zip_path = zip_dir / zip_filename

        # 导出中归属变化或读盘失败时保留调用方原有文件，仅在完整 ZIP 写完后替换。
        temporary = zip_path.with_name(f".{zip_path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with zipfile.ZipFile(temporary, "x", zipfile.ZIP_DEFLATED) as zf:
                # ── 写入项目元信息 ──
                meta = {
                    "project_name": project_name,
                    "exported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "session_count": len(sessions_light),
                    "version": 2,
                    "git_file_count": 0,
                    "skipped_files": {},
                }
                from .project_transfer import pack_images

                packed = set()

                # ── 流式写入会话 JSON（🚀 T4 内存治理）──
                # 逐条「直查 SQLite（不经过 _history_sessions，因此不产生回填常驻）
                # → 立即写 ZIP → 下一条覆盖引用后即可回收」。峰值 = 单条会话，
                # 而非旧实现的整个项目（1283 条 ≈ 1035 MB → 约 17 MB）。
                # 基底仍是轻量条目，只补 messages / system_prompt，保持产物字段不变。
                exported = 0
                for s in sessions_light:
                    session = s
                    sid = s.get("session_id", "")
                    if sid and self._use_sqlite and self._session_store:
                        session = self._load_session_from_store(sid)
                        if session is None:
                            raise OSError(f"导出时无法读取会话 {sid}")
                    # 取清单与读取完整正文不是同一次查询；会话移出项目后禁止导出正文。
                    if (session.get("project") or "默认项目") != project_name or session.get("session_id") != sid:
                        raise OSError(f"导出期间会话归属发生变化 {sid}")
                    pack_images(zf, session, base_paths.get_app_data_dir(), packed)
                    session_id = session.get("session_id", uuid.uuid4().hex[:8])
                    title = session.get("title", "未命名")
                    safe_title = sanitize_filename(title[:50])
                    last_time = session.get("last_time", datetime.now().strftime("%Y-%m-%d"))
                    date_str = last_time[:10]
                    session_filename = f"sessions/{date_str}_{safe_title}_{session_id}.json"
                    zf.writestr(
                        session_filename,
                        json.dumps(base_resources.serialize_for_json(session), option=json.OPT_INDENT_2),
                    )
                    exported += 1
                if exported == 0:
                    raise RuntimeError("无有效会话可写入")

                # ── 写入 Git 仓库信息（如果支持） ──
                git_info = self._collect_git_info(root_dir)
                if git_info:
                    zf.writestr(
                        "git_info.json",
                        json.dumps(base_resources.serialize_for_json(git_info), option=json.OPT_INDENT_2),
                    )

                    # ── 写入 Git 跟踪文件快照 ──
                    if git_info.get("root"):
                        meta["git_file_count"], meta["skipped_files"] = self._add_git_files_to_zip(zf, git_info["root"])
                meta["image_count"] = len(packed)
                zf.writestr("project.json", json.dumps(meta, option=json.OPT_INDENT_2))

            os.replace(temporary, zip_path)
            logger.info(f"[HistoryManager] 项目导出成功: {zip_path}")
            return dict(meta, path=str(zip_path)) if with_summary else str(zip_path)

        except Exception as e:
            logger.error(f"[HistoryManager] 项目导出失败: {e}", exc_info=True)
            # 清理不完整的 ZIP
            if temporary.exists():
                try:
                    temporary.unlink()
                except Exception:
                    pass
            return None

    def _collect_git_info(self, root_dir: str) -> Optional[Dict]:
        """收集 Git 仓库信息"""
        if not root_dir or not os.path.isdir(root_dir):
            return None

        try:
            # 检查是否在 git 仓库中
            git_dir = self._find_git_root(root_dir)
            if not git_dir:
                return None

            result = {
                "root": git_dir,
                "remote": "",
                "branch": "",
                "last_commit_hash": "",
                "last_commit_message": "",
                "last_commit_author": "",
                "last_commit_date": "",
            }

            # 获取 remote
            try:
                r = subprocess.run(
                    ["git", "remote", "get-url", "origin"],
                    cwd=git_dir,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=10,
                )
                if r.returncode == 0:
                    result["remote"] = r.stdout.strip()
            except Exception:
                pass

            # 获取当前分支
            try:
                r = subprocess.run(
                    ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                    cwd=git_dir,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=10,
                )
                if r.returncode == 0:
                    result["branch"] = r.stdout.strip()
            except Exception:
                pass

            # 获取最新提交信息
            try:
                r = subprocess.run(
                    ["git", "log", "-1", "--format=%H%n%s%n%an%n%ci"],
                    cwd=git_dir,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=10,
                )
                if r.returncode == 0:
                    lines = r.stdout.strip().split("\n")
                    if len(lines) >= 4:
                        result["last_commit_hash"] = lines[0]
                        result["last_commit_message"] = lines[1]
                        result["last_commit_author"] = lines[2]
                        result["last_commit_date"] = lines[3]
            except Exception:
                pass

            return result

        except Exception as e:
            logger.debug(f"[HistoryManager] 收集 git 信息失败: {e}")
            return None

    def _find_git_root(self, path: str) -> Optional[str]:
        """从指定路径向上查找 git 根目录"""
        current = os.path.abspath(path)
        while current and os.path.isdir(current):
            if os.path.exists(os.path.join(current, ".git")):
                return current
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent
        return None

    def _add_git_files_to_zip(self, zf, git_root: str):
        """将 Git 跟踪的文件添加到 ZIP（git_files/ 目录）"""
        from collections import Counter

        skipped = Counter()
        try:
            result = subprocess.run(
                ["git", "-c", "core.quotepath=false", "ls-files", "-z"],
                cwd=git_root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
        except (OSError, UnicodeError, subprocess.TimeoutExpired) as exc:
            logger.warning(f"[HistoryManager] 读取 Git 文件列表失败 {exc}")
            return 0, {"未能读取 Git 清单": 1}
        if result.returncode:
            return 0, {"未能读取 Git 清单": 1}
        files = result.stdout.rstrip("\0").split("\0") if "\0" in result.stdout else result.stdout.splitlines()
        added = 0
        if len(files) > 500:
            skipped["超过 500 个文件上限"] = len(files) - 500
        for rel_path in files[:500]:
            path = Path(git_root) / rel_path
            before = len(zf.infolist())
            try:
                if not path.is_file() or path.is_symlink():
                    skipped["缺失或非普通文件"] += 1
                elif path.stat().st_size >= 50 * 1024 * 1024:
                    skipped["达到 50 MiB 上限"] += 1
                else:
                    zf.write(path, arcname=f"git_files/{rel_path}")
                    added += 1
            except OSError as exc:
                # ZipFile.write 中途失败也可能已提交截断的成员，不能把它当作跳过并替换旧包。
                if len(zf.infolist()) != before:
                    raise
                logger.warning(f"[HistoryManager] 未能导出 {rel_path}: {exc}")
                skipped["读取失败"] += 1
        return added, dict(skipped)

    def import_project_archive(self, zip_path: str) -> Optional[Dict]:
        """从 ZIP 压缩包导入完整项目

        导入内容：
        - 项目会话（还原到该项目下）
        - 项目元信息（项目名、git 信息）

        Args:
            zip_path: .drifox_project ZIP 文件路径

        Returns:
            导入结果字典 {project_name, session_count, git_info}，失败返回 None
        """
        if not os.path.isfile(zip_path):
            logger.error(f"[HistoryManager] 导入文件不存在: {zip_path}")
            return None

        # 确保会话已加载
        self._ensure_history_loaded()

        result = {
            "project_name": "导入项目",
            "session_count": 0,
            "git_info": None,
        }

        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                # ── 读取项目元信息 ──
                meta = {}
                if "project.json" in zf.namelist():
                    meta_raw = zf.read("project.json")
                    meta = base_resources.deserialize_from_json(json.loads(meta_raw))
                    result["project_name"] = meta.get("project_name", "导入项目")

                # ── 读取并导入所有会话 ──
                session_files = sorted([n for n in zf.namelist() if n.startswith("sessions/") and n.endswith(".json")])
                bundle = zf if int(meta.get("version", 1)) >= 2 else None
                total = max(len(session_files), int(meta.get("session_count", 0)))
                missing = total - len(session_files)
                result.update(
                    total=total,
                    failed=[],
                    pending=[],
                    copies=0,
                    missing=missing,
                    skipped_files=meta.get("skipped_files") or {},
                )
                for session_file in session_files:
                    session = None
                    try:
                        data = base_resources.deserialize_from_json(json.loads(zf.read(session_file)))
                        session = self._normalize_single_session(data)
                        session["project"] = result["project_name"]
                        if self._import_record(session, bundle=bundle):
                            result["copies"] += 1
                        result["session_count"] += 1
                    except Exception as exc:
                        sid = session and session.get("session_id")
                        pending = sid in self._failed_records if isinstance(sid, str) else False
                        result["pending" if pending else "failed"].append(session_file)
                        logger.warning(f"[HistoryManager] 导入会话文件失败 {session_file}: {exc}")

                imported_count = result["session_count"]
                if not imported_count:
                    return result

                # ── 读取 Git 信息（含原始根路径，用于文件恢复） ──
                if "git_info.json" in zf.namelist():
                    try:
                        git_raw = zf.read("git_info.json")
                        git_info = base_resources.deserialize_from_json(json.loads(git_raw))
                        result["git_info"] = git_info
                        # 保存原始 git 根路径，用于后续文件恢复
                        if git_info.get("root"):
                            result["original_root"] = git_info["root"]
                    except Exception as e:
                        logger.warning(f"[HistoryManager] 读取 git_info.json 失败: {e}")

                # ── 提取 git_files 到临时目录 ──
                git_file_entries = [
                    n for n in zf.namelist() if n.startswith("git_files/") and not n.endswith("/")
                ]
                declared = meta.get("git_file_count")
                if isinstance(declared, int):
                    result["missing_files"] = max(0, declared - len(set(git_file_entries)))
                if git_file_entries:
                    # 不复用同名项目的暂存目录，第二次导入不能清空上次尚未恢复的文件。
                    result["file_errors"] = []
                    try:
                        parent = base_paths.get_app_data_dir() / "project_imports"
                        parent.mkdir(parents=True, exist_ok=True)
                        staging = Path(tempfile.mkdtemp(dir=parent, prefix="project-"))
                        for gf_name in git_file_entries:
                            try:
                                zf.extract(gf_name, staging)
                            except Exception as exc:
                                result["file_errors"].append(gf_name)
                                logger.warning(f"[HistoryManager] 提取项目文件失败 {gf_name}: {exc}")
                        if not result["file_errors"]:
                            result["extract_dir"] = str(staging / "git_files")
                    except OSError as exc:
                        result["file_errors"] = git_file_entries
                        logger.warning(f"[HistoryManager] 无法暂存项目文件 {exc}")

            logger.info(f"[HistoryManager] 项目导入成功: {result['project_name']}, {imported_count} 会话")
            return result

        except zipfile.BadZipFile as e:
            logger.error(f"[HistoryManager] ZIP 文件损坏: {e}")
            return None
        except Exception as e:
            logger.error(f"[HistoryManager] 项目导入异常: {e}", exc_info=True)
            return None
