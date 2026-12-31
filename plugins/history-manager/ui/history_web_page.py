# -*- coding: utf-8 -*-
"""历史会话 Web 页面及其宿主能力适配。"""

from __future__ import annotations

import copy
import json
import os
import sys
import threading
import time
import uuid
import weakref
from collections import Counter, OrderedDict
from collections.abc import Set
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from drifox_zero.sdk import caps_for, format_relative_time, get_message_preview, pool_for, use
from loguru import logger
from PyQt5.QtCore import QPoint, QTimer, pyqtSignal
from PyQt5.QtWidgets import QFileDialog, QMessageBox

from .run_state_overlay import RunStateOverlay, _motion_enabled
from .webui import WebUIPage

plugin_config_store = use("service.extension_host:plugin_config_store")


_FILTER_ALL = "__all__"
_PLUGIN_NAME = "history-manager"
_PREF_KEY = "preferences"
_PREF_KEYS = {
    "pinned",
    "folded",
    "hidden",
    "aliases",
    "sort",
    "layout",
    "order",
    "collapsed",
    "pinSort",
    "pinOrder",
    "sections",
    "sectionOrder",
    "orders",
}
# 运行状态聚合优先级：等待回答 > 出错 > 输出中 > 思考中
_STATE_PRIORITY = {"question": 4, "error": 3, "streaming": 2, "thinking": 1}
# 相对时间按分钟桶缓存：一次刷新遍历全部行，同一分钟内的重复刷新不再逐行解析时间
_RELATIVE_TIME_CACHE: OrderedDict[tuple[str, int], str] = OrderedDict()
# 归档文件元数据缓存：path → (mtime_ns, size, meta)，避免每次刷新重读整个归档 JSON
_ARCHIVE_META_CACHE: dict[str, tuple[int, int, dict]] = {}


def _api(capability: str):
    try:
        return caps_for(capability)
    except Exception:
        return None


def _trigger_ts(record: dict) -> str:
    """会话最近用户触发时间：优先 last_user_ts，存量缺列回退 last_time。"""
    return str(record.get("last_user_ts") or record.get("last_time") or "")


def _known_session_ids(page) -> Set[str]:
    """当前行缓存里出现的所有会话 id（行 + 团队成员）。"""
    return page.__dict__.get("_known_ids", set())


def _with_running_threads(page, records, snapshot, states, temp_records=()):
    """后台首轮早于历史入库。只借用本窗口已经启动的网页线程，不保存空草稿。"""
    box = page.__dict__
    pending = box.setdefault("_thread_rows", {})
    active = {sid for sid, state in states.items() if state in ("streaming", "thinking", "question")}
    # 已知 ID 是整个历史索引的键视图。集合差会遍历右侧视图，改为只查少量活动 ID。
    known = _known_session_ids(page)
    candidates = {sid for sid in active | box.get("_pending_finished", set()) if sid not in known}
    candidates.discard(snapshot.get("session_id"))
    if not candidates and not pending:
        return records

    # 后台首轮持续运行时，合并前的尾部仍相同就复用上次投影，不用遍历整表重查占位行。
    previous = box.get("_rows_cache_records")
    if (
        not candidates
        and not temp_records
        and previous
        and len(previous) == len(pending) + len(records)
        and all(
            row is previous[i] and "_expires" not in row and row["session_id"] in active
            for i, row in enumerate(reversed(pending.values()))
        )
        and previous[len(pending) :] == records
    ):
        return previous

    # 团队成员、临时会话也已有入口。只保留待确认的少量 ID，避免为所有历史重建集合。
    missing = candidates.union(pending)
    missing.difference_update(item.get("session_id") for item in temp_records)
    for record in records:
        if not missing:
            break
        missing.discard(record.get("session_id"))
        if members := record.get("members"):
            missing.difference_update(member.get("session_id") for member in members)
    candidates &= missing
    window_id = snapshot.get("window_id")
    if candidates and window_id and callable(opened := _api("session.list")):
        try:
            sessions = opened(window_id=window_id, metadata_only=True)
        except Exception as exc:
            logger.debug("读取后台会话列表失败: {}", exc)
            sessions = []
        for item in sessions or []:
            sid = item.get("session_id")
            if sid in candidates and item.get("thread"):
                pending[sid] = {
                    "session_id": sid,
                    "title": item.get("title") or "新对话",
                    "project": item.get("project") or "默认项目",
                    "last_user_ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                }

    # 终态通知可能先于异步历史写入。仅对尚未入库的结束行短时补查，失败不留下幽灵行。
    now = time.monotonic()
    waiting = False
    for sid, row in list(pending.items()):
        if sid not in missing:
            del pending[sid]
        elif sid in active:
            row.pop("_expires", None)
        elif now >= row.setdefault("_expires", now + 5):
            del pending[sid]
            box.get("_unread", set()).discard(sid)
        else:
            waiting = True
    timer = box.get("_thread_timer")
    if waiting and timer is not None and not timer.isActive() and page.isVisible():
        timer.start()
    return [*reversed(pending.values()), *records] if pending else records


def _apply_unread_transitions(page, states: dict[str, str], current_id: str | None = None) -> None:
    """把运行态 → 结束态的后台会话标成未读。"""
    box = page.__dict__
    unread = box.setdefault("_unread", set())
    pending = box.setdefault("_pending_finished", set())
    if current_id is None:
        current_id = str(page._snapshot().get("session_id") or "")
    known = _known_session_ids(page)
    finished = pending.union(sid for sid, old in box.get("_last_states", {}).items() if old)
    pending.difference_update(finished)
    for sid in finished:
        if sid and sid != current_id and not states.get(sid) and sid in known:
            unread.add(sid)
    # 用户手动把当前会话标为未读时，等到重新打开它才清除。
    if current_id != box.get("_manual_unread_current"):
        box.pop("_manual_unread_current", None)
    if current_id and not box.get("_manual_unread_current"):
        unread.discard(current_id)
    box["_last_states"] = dict(states)


def _mark_rows_changed(page) -> None:
    page._rows_version = int(page.__dict__.get("_rows_version", 0)) + 1


def _mark_pushed_state(page) -> None:
    """全量 data 已下发前端：把当前状态/未读记为推送基线（增量 patch 的比较基准）。"""
    box = page.__dict__
    box["_pushed_states"] = dict(box.get("_last_states") or {})
    # 缓存快照只替换不修改，推送后可直接共用直到下次未读变化。
    box["_pushed_unread"] = box.get("_cached_unread", set())
    box.pop("_state_dirty", None)


def _sync_activity(page, states: dict[str, str], current_id: str | None = None, *, publish: bool = False) -> None:
    """只访问变化的会话及其团队。行缓存与前端可能各停在不同的状态。"""
    box = page.__dict__
    previous = box.get("_last_states", {})
    old_unread = box.get("_cached_unread", set())
    pushed = box.get("_pushed_states", previous)
    pushed_unread = box.get("_pushed_unread", old_unread)
    _apply_unread_transitions(page, states, current_id=current_id)
    unread = box["_unread"]
    changed = set()
    if old_unread != unread:
        changed = old_unread ^ unread
        box["_cached_unread"] = set(unread)
    if previous != states:
        changed.update(sid for sid in previous.keys() | states.keys() if previous.get(sid) != states.get(sid))
    if publish:
        if pushed_unread is not old_unread:
            changed.update(pushed_unread ^ unread)
        if pushed != states:
            changed.update(sid for sid in pushed.keys() | states.keys() if pushed.get(sid) != states.get(sid))
    if not changed:
        if publish:
            box.pop("_state_dirty", None)
        return

    rows, row_sids, member_sids, _ = page._rows_cache
    row_states, member_states, row_unread, member_unread = {}, {}, {}, {}
    for index in {page._row_index[sid] for sid in changed if sid in page._row_index}:
        row, sid, sids = rows[index], row_sids[index], member_sids[index]
        value, before = states.get(sid, ""), pushed.get(sid, "")
        if row["team"]:
            value = page._dominant_state(states.get(key, "") for key in sids if key) or value
            before = page._dominant_state(pushed.get(key, "") for key in sids if key) or before
        row["state"] = value
        if before != value:
            row_states[row["id"]] = value
        now_unread, was_unread = sid in unread, sid in pushed_unread
        for member, key in zip(row["members"], sids):
            member["state"] = states.get(key, "") if key else ""
            member["unread"] = key in unread
            if member["state"] != pushed.get(key, ""):
                member_states[member["id"]] = member["state"]
            if member["unread"] != (key in pushed_unread):
                member_unread[member["id"]] = member["unread"]
            now_unread |= member["unread"]
            was_unread |= key in pushed_unread
        row["unread"] = now_unread
        if now_unread != was_unread:
            row_unread[row["id"]] = now_unread
    if publish:
        _mark_pushed_state(page)
        if row_states or member_states or row_unread or member_unread:
            patch = {"rows": row_states, "members": member_states}
            if row_unread:
                patch["unreadRows"] = row_unread
            if member_unread:
                patch["unreadMembers"] = member_unread
            page.emit("state", patch)


def _text_edits(page, records: list[dict]) -> dict[int, dict] | None:
    """只允许原位置普通会话的展示字段变更。结构变化或大批更新回退到完整快照。"""
    previous = page._rows_cache_records
    if previous is None or len(previous) != len(records):
        return None
    if previous == records:
        return {}
    edits = {}
    for before, after in zip(previous, records):
        if before is after or before == after:
            continue
        sid = after.get("session_id")
        if (
            not sid
            or sid != before.get("session_id")
            or sid not in page._row_index
            or before.get("team_run_id")
            or after.get("team_run_id")
            or before.get("members")
            or after.get("members")
            or before.get("project") != after.get("project")
            or before.get("pinned") != after.get("pinned")
            or before.get("worktree_path") != after.get("worktree_path")
            or len(edits) >= 128
        ):
            return None
        edits[page._row_index[sid]] = after
    return edits


def _team_labels(members):
    """仅同名角色附带窗口号。展示名不参与恢复、选择或生成成员 ID。"""
    labels = []
    for member in members:
        name = str(member.get("agent_name") or member.get("title") or "团队成员")
        window = str(member.get("window_id") or "")
        short = "w" + window[4:] if window.startswith("win_") else window
        suffix = f"·{short}" if short else ""
        labels.append((name.removesuffix(suffix), suffix, name))
    counts = Counter(base for base, _, _ in labels)
    return [base + suffix if counts[base] > 1 else name for base, suffix, name in labels]


def _history_row(page, record, sid, project, run_id, members, selected, state, stamp):
    row = {
        "id": f"{run_id}:{project}" if run_id else sid,
        "session_id": sid,
        "title": str(record.get("title") or record.get("team_name") or "未命名会话"),
        "desc": str(record.get("preview") or ""),
        "project": project,
        "branch": page._branch(str(record.get("worktree_path") or "")),
        "team": run_id,
        "members": members,
        "selected": selected,
        "pinned": bool(record.get("pinned", False)),
        "state": state,
        "unread": False,
        "meta": page._relative_time(stamp),
    }
    if run_id and record.get("message_count") is not None:
        row["rounds"] = record["message_count"]
    return row


def _prepend_history(page, records, current_id, states) -> bool:
    """续聊或新建一条普通会话。只有余下记录逐条相同才可复用原投影。"""
    before = page._rows_cache_records
    if not before or len(records) not in (len(before), len(before) + 1):
        return False
    record = records[0]
    sid = record.get("session_id")
    stamp = _trigger_ts(record)
    if (
        not isinstance(sid, str)
        or not sid
        or sid == before[0].get("session_id")
        or record.get("team_run_id")
        or record.get("members")
        or not stamp
        or stamp < _trigger_ts(before[0])
    ):
        return False
    rows, ids, members, times = page._rows_cache
    # 到达历史上限时新会话会挤出末行。其他淘汰位置、团队拆合一律回退。
    remove = page._row_index.get(sid, len(records) - 1)
    if (
        len(rows) != len(before)
        or (remove < len(rows) and (not ids[remove] or rows[remove]["team"] or members[remove]))
        or before[:remove] != records[1 : remove + 1]
        or before[remove + 1 :] != records[remove + 1 :]
    ):
        return False

    rows = rows.copy()  # 发往旧文档的快照仍保留原顺序
    dropped = ""
    if remove < len(rows):
        dropped = ids.pop(remove)
        rows.pop(remove)
        members.pop(remove)
        times.pop(remove)
        page._preview_dirs.pop(dropped, None)
        page._row_index.pop(dropped, None)
        if dropped != sid:
            page._unread.discard(dropped)
    project = str(record.get("project") or "默认项目")
    row = _history_row(page, record, sid, project, "", [], sid == current_id, states.get(sid, ""), stamp)
    row["unread"] = sid in page._unread
    if directory := record.get("worktree_path"):
        page._preview_dirs[sid] = str(directory)
    rows.insert(0, row)
    ids.insert(0, sid)
    members.insert(0, ())
    times.insert(0, stamp)
    for i in range(remove + 1):
        if ids[i]:
            page._row_index[ids[i]] = i
        for member in members[i]:
            if member:
                page._row_index[member] = i
    if dropped and before[remove].get("project") != project:
        page._row_projects = {item["project"] for item in rows}
    else:
        page._row_projects.add(project)
    selected = page._row_index.get(current_id)
    page._selected_row = rows[selected]["id"] if selected is not None else ""
    page._rows_cache = (rows, ids, members, times)
    page._rows_cache_records = list(records)
    page._ui_rev = page.__dict__.get("_ui_rev", 0) + 1
    # 同一轮里旧位置上积累的标题/时间补丁不得覆盖新行。
    if edits := page.__dict__.get("_pending_edits"):
        edits.pop(sid, None)
        edits.pop(dropped, None)
    page.__dict__.setdefault("_pending_fronts", []).append({"remove": remove, "drop": dropped, "row": row})
    return True


def _current_rev(
    page, projects: list[str], window_id: str, finder: bool, embedded: bool, motion: bool, structure_extra=None
) -> int:
    """结构版本只在需要整表同步时改变。切换窗口和选中行共用轻量补丁。"""
    box = page.__dict__
    meta_key = (
        page._tab,
        page._filter,
        tuple(projects),
        finder,
        embedded,
        motion,
        box.get("_rows_version", 0),
        json.dumps(page._preferences, sort_keys=True, ensure_ascii=False, default=str),
        structure_extra,
    )
    selection = (window_id, box.get("_selected_row", ""))
    rev = box.get("_ui_rev", 0)
    if meta_key != box.get("_last_meta_key"):
        rev += 1
        box["_last_meta_key"] = meta_key
        box["_structure_rev"] = rev
    elif selection != box.get("_selection_key"):
        rev += 1
    box["_selection_key"] = selection
    box["_ui_rev"] = rev
    return rev


def _history_update(page, data: dict, previous: int | None) -> tuple[str, dict] | None:
    """推送与点击回包走同一条版本判断。绝对选中 ID 可安全合并连续切换。"""
    rev = data.get("rev")
    box = page.__dict__
    box["_last_emitted_rev"] = rev
    edits = box.pop("_pending_edits", None)
    fronts = box.pop("_pending_fronts", None)
    if (
        page._tab == "history"
        and box.get("_rows_cache_key") is not None
        and previous is not None
        and rev is not None
        and box.get("_structure_rev", rev) <= previous <= rev
    ):
        _sync_activity(page, box["_last_states"], box["_rows_cache_key"][0], publish=True)
        if previous == rev:
            return None
        delta = {"id": box["_selected_row"], "windowId": data["windowId"], "rev": rev, "base": box["_structure_rev"]}
        if fronts:
            delta["fronts"] = fronts
        if edits:
            delta["edits"] = edits
        if edits or fronts:
            # 补丁只留一轮，持有更早版本的调用方须取新快照。
            box["_structure_rev"] = rev
        return "delta", delta
    if rev is not None and previous == rev:
        return None
    # 点击请求可能基于不同版本且乱序返回。完整回包消耗了补丁，后续旧请求也须取整表。
    if rev is not None and (edits or fronts):
        box["_structure_rev"] = rev
    _mark_pushed_state(page)
    return "data", data


class HistoryPage(WebUIPage):
    """项目树历史页，前端由 view.js/view.css 渲染。"""

    # 项目树是高频返回页面，窗口最小化或暂时切页时多保留一会儿，避免重启 Servo 后白屏。
    _VIEW_RETENTION_MS = 120_000

    closed = pyqtSignal()

    def _page_script(self) -> str:
        if self._script_cache is None:
            self._script_cache = self._read_asset("tree.js", "") + "\n" + self._read_asset("view.js", self.script)
        return self._script_cache

    def sidebar_data(self) -> dict:
        """复用已绑定页面的全局行缓存。不要更改筛选、选中、未读或保存分区草稿。"""
        rows, projects = HistoryPage._sidebar_rows(self)
        projects.update(row["project"] for row in rows if row.get("project") and not row.get("temp"))
        return {
            "rows": [dict(row, members=[dict(m) for m in row["members"]]) for row in rows],
            "projects": sorted(projects),
            "preferences": copy.deepcopy(self._preferences),
        }

    def __init__(self, parent=None, context: dict | None = None):
        self.context = context or {}
        self._session_preview = None
        self._preview_dirs: dict[str, str] = {}
        self._tab = "history"
        self._filter = _FILTER_ALL
        self._preferences: dict[str, Any] = {
            "pinned": [],
            "folded": [],
            "hidden": [],
            "aliases": {},
            "sort": "recent",
            "layout": "group",
            "order": [],
            "collapsed": [],
        }
        self._preferences.update(self._load_preferences())
        self._prefs_saved = copy.deepcopy(self._preferences)
        self._member_lookup: dict[str, dict] = {}
        self._last_states: dict[str, str] = {}
        self._rows_cache: tuple[list[dict], list[str], list[list[str]], list[str]] | None = None
        self._rows_cache_key: tuple | None = None
        self._rows_cache_records: list[dict] | None = None
        # 未读会话集合：后台会话从运行态结束（run_finished/run_stopped）时记录，
        # 点击该会话（rpc_select）或成为当前会话后清除。
        self._unread: set[str] = set()
        self._pending_finished: set[str] = set()
        self._callback_states: dict[str, str] = {}
        # 数据版本：rows 或页面元信息变化时递增，前端按 rev 跳过重复 apply。
        self._rows_version = 0
        self._ui_rev = 0
        self._last_meta_key = None
        self._last_emitted_rev = None
        self._activity_subscribed = False
        self._states_subscribed = False
        self._state_timer = None
        super().__init__(parent)
        # PyQt 销毁时不再调用页面自身的绑定槽。独立回调只弱引用页面，避免监听器一直留住历史。
        page_ref = weakref.ref(self)

        def release_activity():
            if (page := page_ref()) is not None:
                page._release_activity_subscriptions()

        self.destroyed.connect(release_activity)
        # QTimer 必须在 QObject 基类构造之后创建（PyQt 子对象 parent 校验）
        self._state_timer = QTimer(self)
        self._state_timer.setSingleShot(True)
        self._state_timer.setInterval(120)
        self._state_timer.timeout.connect(self._emit_state_refresh)
        self._thread_timer = QTimer(self)
        self._thread_timer.setSingleShot(True)
        self._thread_timer.setInterval(350)
        self._thread_timer.timeout.connect(self.refresh)
        # 低频对账：状态/未读事件偶发丢失时按推送基线补发（不可见页不取数）
        self._state_reconcile_timer = QTimer(self)
        self._state_reconcile_timer.setInterval(30_000)
        self._state_reconcile_timer.timeout.connect(self._reconcile_state_patch)
        # 运行状态圆点的呼吸/旋转动画：Qt 透明覆盖层播放预渲染帧（见 run_state_overlay.py）
        self._run_state_overlay = RunStateOverlay(self)
        self._sync_run_state_overlay()
        # 当前弹出的右键菜单（QMenu / PickerPopup）。exec_ 是嵌套事件循环，
        # 切标签/连续右键时可能在旧菜单未关时又进来一次；弹新菜单前先关旧的，
        # 避免两个菜单叠加（表现为残留上个标签页的菜单、点一下弹两个）。
        self._active_menu = None

    @property
    def card(self):
        return self

    def build(self) -> None:
        self._subscribe_activity()
        # 新文档/重建 view 后必须重新下发全量数据，不受上一份文档的 rev 去重影响
        self._last_emitted_rev = None
        self.refresh()

    def _subscribe_activity(self) -> None:
        """订阅跨窗口对话活动与活动表状态：运行状态变化时刷新行上的状态标识（节流）。

        能力返回退订句柄（callable，truthy），存下来供页面销毁时解绑。
        """
        api = _api("conversation.activity")
        if not api:
            return
        box = self.__dict__
        for name, flag, unsubscribe in (
            ("subscribe", "_activity_subscribed", "_unsub_activity"),
            ("subscribe_states", "_states_subscribed", "_unsub_states"),
        ):
            if box.get(flag) or not callable(subscribe := api.get(name)):
                continue
            try:
                handle = subscribe(self._on_activity)
            except Exception:
                continue
            box[flag] = bool(handle)
            if callable(handle):
                box[unsubscribe] = handle

    def _release_activity_subscriptions(self, *_args) -> None:
        """页面销毁时解绑活动监听（防已销毁实例继续收事件空跑）。"""
        box = self.__dict__
        for key in ("_unsub_activity", "_unsub_states"):
            handle = box.pop(key, None)
            if callable(handle):
                try:
                    handle()
                except Exception:
                    pass
        self._activity_subscribed = False
        self._states_subscribed = False

    def _reconcile_state_patch(self) -> None:
        """低频对账：状态增量事件偶发丢失时按推送基线补发（不可见页不取数）。"""
        if not getattr(self, "_ready", False):
            return
        self._emit_state_refresh()

    def _on_activity(self, payload=None) -> None:
        # 活动表状态回调（subscribe_states）带 {session_id, state}；从运行态转为
        # state=""（结束/移出活动表）时登记 pending，等 _emit_state_refresh 统一
        # 校验并标未读（当前会话 / 不存在于历史列表的临时会话不标）。
        # 回调可能来自 worker 线程（post_to_main 降级路径）：统一回主线程——跨线程
        # 操作 QTimer 会失败被吞，这次事件就丢了。
        if threading.current_thread() is not threading.main_thread():
            from drifox_zero.sdk import post_to_main

            if post_to_main(lambda p=payload: self._on_activity(p)):
                return
        ended_now = False
        new_row = False
        if isinstance(payload, dict) and "state" in payload and "event_type" not in payload:
            sid = str(payload.get("session_id") or "")
            state = str(payload.get("state") or "")
            if sid:
                box = self.__dict__
                callback_states = box.setdefault("_callback_states", {})
                prev = callback_states.get(sid, "")
                if state:
                    new_row = not prev and sid not in _known_session_ids(self)
                    callback_states[sid] = state
                    box.setdefault("_ended_sids", set()).discard(sid)
                else:
                    callback_states.pop(sid, None)
                    # 活动表已移出该会话：窗口级 _ai_state 可能还没复位（收尾忙时
                    # 晚于 120ms 刷新），记下已结束让 _runtime_states 忽略残留。
                    box.setdefault("_ended_sids", set()).add(sid)
                    ended_now = True
                if prev and not state:
                    box.setdefault("_pending_finished", set()).add(sid)
        # 不可见（两实例并存时的隐藏页）不跑定时器：记脏，showEvent 的 refresh 补刷
        visible = getattr(self, "isVisible", None)
        if callable(visible):
            try:
                if not visible():
                    self.__dict__["_state_dirty"] = True
                    return
            except RuntimeError:
                return
        if ended_now or new_row:
            # 新会话首现和结束都不等工具事件的 120ms 节流窗口。
            self._emit_state_refresh()
            return
        # 活动事件高频（每次工具调用一对）：节流合并——首个事件启动定时器，
        # 后续事件不重置。debounce 会被连续事件无限推迟，状态标识迟迟不刷新。
        timer = self._state_timer
        if timer is None:
            return
        try:
            if not timer.isActive():
                timer.start()
        except RuntimeError:
            pass

    def _emit_state_refresh(self) -> None:
        if self._tab != "history":
            return
        # 不可见页不跑状态刷新（两实例并存时隐藏页空转）；记脏，showEvent 的 refresh 补刷
        visible = getattr(self, "isVisible", None)
        if callable(visible):
            try:
                if not visible():
                    self.__dict__["_state_dirty"] = True
                    return
            except RuntimeError:
                return
        if self._rows_cache is None or self._rows_cache_key is None:
            self.emit("data", self._data())
            _mark_pushed_state(self)
            return
        ended = self.__dict__.get("_ended_sids")
        states = self._runtime_states(ended) if ended else self._runtime_states()
        # 状态补丁只能改已有行。新出现的会话需要先建行，后台结束时再与正式记录对齐。
        box = self.__dict__
        previous = box.get("_pushed_states", box.get("_last_states", {}))
        threads = box.get("_thread_rows", {})
        started = (states.keys() - previous.keys()) | box.get("_pending_finished", set())
        known = _known_session_ids(self)
        if (
            any(sid not in known or sid in threads for sid in started)
            or any(sid in previous and sid not in states for sid in threads)
            or box.get("_pending_fronts")
        ):
            self.refresh()
            return
        _sync_activity(self, states, publish=True)

    def _sync_run_state_overlay(self, raise_top: bool = True) -> None:
        """覆盖层与页面同尺寸；raise_top=False 用于 resize 逐帧同步（不重复抬升）。"""
        overlay = getattr(self, "_run_state_overlay", None)
        if overlay is None:
            return
        overlay.setGeometry(self.rect())
        if raise_top:
            overlay.raise_()

    def _create_view(self) -> None:
        # view 重建会重新 addWidget 到布局尾部，须把覆盖层再抬到最上
        super()._create_view()
        view = self._view
        if view is not None:
            # 关闭缩放：接住 controlWheel 后 WebView 不再自行 setZoomFactor，
            # Ctrl/Cmd+滚轮与触控板捏合都不再改页面倍率。
            view.controlWheel.connect(lambda *_: None)
        self._sync_run_state_overlay()

    def resizeEvent(self, event):  # noqa: N802 - Qt 回调
        self._hide_session_preview()
        super().resizeEvent(event)
        # 侧栏拖动时逐帧 resize：只跟尺寸，不做 raise_（栈序未变，重复 raise 会强制重绘）
        self._sync_run_state_overlay(False)

    def showEvent(self, event):  # noqa: N802 - Qt 回调
        """重新可见（侧栏展开 / 切回）时补一次刷新，避免隐藏期数据过期。"""
        super().showEvent(event)
        self._sync_run_state_overlay()
        overlay = getattr(self, "_run_state_overlay", None)
        if overlay is not None:
            overlay.resume()
        # JS 侧按 sig 短路同步：隐藏期若覆盖层丢过坐标，普通 draw 不会重发 → 强制重同步
        self.run_js("window.__drifoxResyncRunState && window.__drifoxResyncRunState()")
        if self._ready:
            self.refresh()
        timer = getattr(self, "_state_reconcile_timer", None)
        if timer is not None and not timer.isActive():
            timer.start()

    def hideEvent(self, event):  # noqa: N802 - Qt 回调
        self._hide_session_preview()
        overlay = getattr(self, "_run_state_overlay", None)
        if overlay is not None:
            overlay.pause()
        for key in ("_state_reconcile_timer", "_thread_timer"):
            timer = getattr(self, key, None)
            if timer is not None:
                timer.stop()
        super().hideEvent(event)

    def refresh_style(self) -> None:
        super().refresh_style()
        overlay = getattr(self, "_run_state_overlay", None)
        if overlay is not None:
            overlay.refresh_theme()

    @staticmethod
    def _runtime_states(ended=None) -> dict[str, str]:
        """当前各会话的运行状态：session_id → streaming/thinking/question/error。

        数据源 conversation.activity.sessions()（存活窗口当前会话）与
        states()（ConversationService 活动表，含已切走后仍在后台运行的会话）；
        idle 不收录（无标识）。ended：活动表已移出（刚结束）的会话，
        sessions() 里窗口 _ai_state 尚未复位的残留不采信；活动表 states()
        非空时仍照常覆盖（重新开始的权威来源）。
        """
        api = _api("conversation.activity")
        if not api:
            return {}
        out: dict[str, str] = {}
        ended = ended or ()
        sessions = api.get("sessions")
        if callable(sessions):
            try:
                rows = sessions()
            except Exception:
                rows = None
            stale = set()
            for row in rows or ():
                sid = str(row.get("session_id") or "")
                state = str(row.get("state") or "")
                if sid and state and state != "idle":
                    if sid in ended:
                        stale.add(sid)
                    else:
                        out[sid] = state
            # 只需屏蔽窗口还没复位的旧状态。读取失败时保留标记，成功后释放已关闭的会话 ID。
            if rows is not None and isinstance(ended, set):
                ended.intersection_update(stale)
        states = api.get("states")
        if callable(states):
            try:
                active = states() or {}
            except Exception:
                active = {}
            for sid, state in active.items():
                sid = str(sid or "")
                state = str(state or "")
                if sid and state and state != "idle":
                    out[sid] = state
        return out

    @staticmethod
    def _dominant_state(states) -> str:
        best = ""
        for state in states:
            if _STATE_PRIORITY.get(state, 0) > _STATE_PRIORITY.get(best, 0):
                best = state
        return best

    def refresh(self) -> None:
        # select 内部可能连续触发多次宿主广播，调用结束后统一回复最新状态。
        if self.__dict__.get("_selecting"):
            return
        update = _history_update(self, self._data(), self.__dict__.get("_last_emitted_rev"))
        if update:
            self.emit(*update)

    def refresh_data(self) -> None:
        self.refresh()

    def show_card(self) -> None:
        self.setVisible(True)
        self.refresh()

    def set_opacity(self, opacity: float) -> None:
        try:
            self.setWindowOpacity(max(0.0, min(1.0, float(opacity))))
        except RuntimeError, TypeError, ValueError:
            pass

    def open_search(self) -> None:
        """侧栏搜索按钮：切换搜索栏显隐（点击打开、再点收起），键盘输入交给历史页。"""
        if self.isVisible() and self.view is not None:
            self.view.setFocus()
            self.emit("open-search", True)

    def open_project_selector(self) -> None:
        # 隐藏页面（侧栏收起 / 浮动卡未显示）不得弹菜单：DOM 布局是旧的，
        # host rect 映射出的屏幕坐标已错位，还会和可见页的菜单双弹。
        if not self.isVisible():
            return
        self.emit("project-panel", True)

    def collapse_project_selector(self) -> None:
        self.emit("project-panel", False)

    def refresh_project_selector_data(self) -> None:
        self.refresh()

    def set_current_project(self, project: str) -> None:
        """窗口切项目（宿主 ``_on_project_selected`` 等入口驱动）。

        旧卡片接口兼容：宿主三处切项目路径都会调本方法，缺失会让整条
        ``_on_project_selected`` 在新建会话前中断（前端弹「操作未生效」）。

        项目树默认视图是「全部项目」（``state.filter === filterAll``）；宿主
        切项目不改变树范围，只有页面已聚焦某项目时才把过滤跟随到新项目
        （保持旧卡片「过滤跟随窗口项目」的语义）。
        """
        project = str(project or "")
        if not project or self._filter in (_FILTER_ALL, project):
            return
        self._filter = project
        self.refresh()

    @staticmethod
    def _snapshot() -> dict:
        reader = _api("window.current")
        if not callable(reader):
            return {}
        try:
            value = reader() or {}
            return value if isinstance(value, dict) else {}
        except Exception:
            return {}

    @staticmethod
    def _project_names() -> list[str]:
        for capability, method in (("project.read", "list"), ("session.history", "projects")):
            api = _api(capability)
            if api:
                try:
                    names = api[method]()
                    if names:
                        return sorted({str(name) for name in names if name})
                except Exception:
                    pass
        return []

    @staticmethod
    def _relative_time(value: str) -> str:
        if not value:
            return ""
        bucket = int(time.time() // 60)
        key = (value, bucket)
        cached = _RELATIVE_TIME_CACHE.get(key)
        if cached is not None:
            return cached
        try:
            out = str(format_relative_time(value) or "")
        except Exception:
            out = str(value)
        if len(_RELATIVE_TIME_CACHE) >= 5000:
            # 覆盖默认历史上限。连续淘汰时避免每次从头跳过已删除的键。
            _RELATIVE_TIME_CACHE.popitem(last=False)
        _RELATIVE_TIME_CACHE[key] = out
        return out

    @staticmethod
    def _branch(path: str) -> str:
        return os.path.basename(path.rstrip("/\\\\")) if path else ""

    def _sidebar_rows(self):
        api = _api("session.history")
        if api and callable(api.get("sidebar")):
            records, projects = api["sidebar"]()
            return self._history_rows(records), set(projects)
        return self._history_rows(), set(self._project_names())

    def _history_rows(self, records=None) -> list[dict]:
        api = _api("session.history")
        if not api:
            return []
        try:
            if records is None:
                records = api["list"](None, True) or []
        except Exception:
            return []

        snapshot = self._snapshot()
        current_id = str(snapshot.get("session_id") or "")
        ended = self.__dict__.get("_ended_sids")
        states = self._runtime_states(ended) if ended else self._runtime_states()
        # 当前窗口的临时会话（不落盘、不属于任何项目）：只进「最近」分组
        temp_api = api.get("temp_sessions") if isinstance(api, dict) else None
        try:
            temp_records = list(temp_api() or []) if callable(temp_api) else []
        except Exception:
            temp_records = []
        records = _with_running_threads(self, records, snapshot, states, temp_records)
        temp_sig = tuple(
            (
                str(item.get("session_id") or ""),
                str(item.get("title") or ""),
                str(item.get("preview") or ""),
                _trigger_ts(item),
            )
            for item in temp_records
        )
        cache_key = (current_id, temp_sig)
        # 轻量记录由 HistoryManager 在写入时整批失效。相同对象的列表比较由
        # Python 在 C 层完成；重建后内容相同也无需推送。
        cached = self._rows_cache
        bucket = int(time.time() // 60)
        edits = None
        if cached is not None and self._rows_cache_key is not None and self._rows_cache_key[1] == temp_sig:
            edits = _text_edits(self, records)
            if (
                edits is None
                and not temp_sig
                and len(self.__dict__.get("_pending_fronts", ())) < 64
                and _prepend_history(self, records, current_id, states)
            ):
                cached = self._rows_cache
                edits = {}
        if edits is not None:
            rows, row_sids, member_sids, times = cached
            previous = self._rows_cache_key[0]
            if previous != current_id or edits:
                # 尚在队列中的旧快照保持它自己的选中态，其他会话沿用原对象。
                rows = rows.copy()
                self._rows_cache = (rows, row_sids, member_sids, times)
                self._rows_cache_key = cache_key
            if previous != current_id:
                old = self._row_index.get(previous)
                new = self._row_index.get(current_id)
                if old is not None:
                    rows[old] = dict(rows[old], selected=False)
                if new is not None:
                    rows[new] = dict(rows[new], selected=True)
                self._selected_row = rows[new]["id"] if new is not None else ""
            _sync_activity(self, states, current_id)
            changed = {}
            if edits:
                self._rows_cache_records = list(records)
                for index, record in edits.items():
                    row = rows[index]
                    times[index] = _trigger_ts(record)
                    fields = {
                        "title": str(record.get("title") or record.get("team_name") or "未命名会话"),
                        "desc": str(record.get("preview") or ""),
                        "meta": self._relative_time(times[index]),
                    }
                    diff = {k: v for k, v in fields.items() if row[k] != v}
                    if diff:
                        rows[index] = {**row, **diff}
                        changed[row["id"]] = diff
            if bucket != self._time_bucket:
                self._time_bucket = bucket
                # 超过一周且已显示月日的标准时间不会按分钟变化。按当前本地日期判断，
                # 跨时区或系统时间回拨到最近一周时仍交回原格式化器。
                cutoff = (datetime.now() - timedelta(days=7)).date().isoformat()
                for row, stamp in zip(rows, times):
                    if len(stamp) == 19 and stamp < cutoff and row["meta"] == stamp[5:10]:
                        continue
                    meta = self._relative_time(stamp)
                    if row["meta"] != meta:
                        row["meta"] = meta
                        changed.setdefault(row["id"], {})["meta"] = meta
            if changed:
                pending = self.__dict__.setdefault("_pending_edits", {})
                for sid, fields in changed.items():
                    pending.setdefault(sid, {}).update(fields)
                self._ui_rev = self.__dict__.get("_ui_rev", 0) + 1
            return rows
        self.__dict__.pop("_pending_fronts", None)
        self.__dict__.pop("_pending_edits", None)
        self._member_lookup.clear()
        self._preview_dirs = {}
        rows = []
        row_sids = []
        member_sids = []
        times = []
        row_index: dict[str, int] = {}
        # 临时会话行（当前窗口内存，不落盘）：project 留空 = 不属于任何项目，
        # 前端只把它们放进「最近」分组，不进项目分组/全部会话
        for item in temp_records:
            sid = str(item.get("session_id") or "")
            if not sid:
                continue
            last_time = _trigger_ts(item)
            row_sids.append(sid)
            member_sids.append(())
            times.append(last_time)
            row_index[sid] = len(rows)
            rows.append(
                {
                    "id": sid,
                    "session_id": sid,
                    "title": str(item.get("title") or "临时会话"),
                    "desc": str(item.get("preview") or ""),
                    "project": "",
                    "branch": "",
                    "team": "",
                    "members": [],
                    "selected": sid == current_id,
                    "pinned": False,
                    "state": states.get(sid, ""),
                    "unread": False,
                    "meta": self._relative_time(last_time),
                    "temp": True,
                }
            )
        for record in records:
            project = str(record.get("project") or "默认项目")
            run_id = str(record.get("team_run_id") or "")
            row_sid = str(record.get("session_id") or "")
            members = []
            sids = []
            selected = bool(row_sid and row_sid == current_id)
            entries = record.get("members") or ()
            labels = _team_labels(entries) if len(entries) > 1 else ()
            for index, member in enumerate(entries):
                sid = str(member.get("session_id") or "")
                name = str(member.get("agent_name") or member.get("title") or "团队成员")
                key = sid or "team-member:" + ":".join((run_id, str(member.get("window_id") or ""), name))
                entry = dict(member)
                entry["team_run_id"] = run_id
                self._member_lookup[key] = entry
                state = states.get(sid, "") if sid else ""
                sids.append(sid)
                if sid:
                    row_index[sid] = len(rows)
                members.append(
                    {
                        "id": key,
                        "session_id": sid,
                        "name": labels[index] if labels else name,
                        "title": str(member.get("title") or ""),
                        "state": state,
                        "unread": False,
                    }
                )
                selected = selected or bool(sid and sid == current_id)
            row_state = states.get(row_sid, "")
            if run_id:
                row_state = self._dominant_state(member["state"] for member in members) or row_state
            if directory := record.get("worktree_path"):
                self._preview_dirs[f"{run_id}:{project}" if run_id else row_sid] = str(directory)
            if row_sid:
                row_index[row_sid] = len(rows)
            row_sids.append(row_sid)
            member_sids.append(sids or ())
            last_time = _trigger_ts(record)
            times.append(last_time)
            rows.append(_history_row(self, record, row_sid, project, run_id, members, selected, row_state, last_time))
        self._row_index = row_index
        # 只读成员视图随前插和淘汰自动更新，避免再维护整份会话 ID 集合。
        self._known_ids = row_index.keys()
        self._selected_row = rows[row_index[current_id]]["id"] if current_id in row_index else ""
        self._time_bucket = bucket
        self._row_projects = {row["project"] for row in rows if row["project"]}
        _apply_unread_transitions(self, states, current_id=current_id)
        # 只有重建索引或前插淘汰末行会让已知会话消失，普通状态更新不用扫描全部未读项。
        unread = self._unread
        unread.difference_update([sid for sid in unread if sid not in row_index])
        self._cached_unread = set(unread)
        # 构造时行和成员均已标为已读，只有存在未读会话才需要第二遍归并。
        if unread:
            for index, row in enumerate(rows):
                sid = row_sids[index]
                row_unread = bool(sid and sid in unread)
                for member, key in zip(row["members"], member_sids[index]):
                    member["unread"] = bool(key and key in unread)
                    row_unread |= member["unread"]
                row["unread"] = row_unread
        self._rows_cache = (rows, row_sids, member_sids, times)
        self._rows_cache_key = cache_key
        self._rows_cache_records = list(records)
        _mark_rows_changed(self)
        return rows

    @staticmethod
    def _archive_meta(path: str) -> dict:
        """归档文件元数据（title/last_time/preview），按 mtime+size 缓存。

        归档 JSON 含完整 messages，每次刷新重读整个文件会阻塞主线程。
        """
        try:
            st = os.stat(path)
        except OSError:
            return {}
        cached = _ARCHIVE_META_CACHE.get(path)
        if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            return cached[2]
        meta: dict = {}
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            messages = data.get("messages") or []
            meta = {
                "title": str(data.get("title") or ""),
                "last_user_ts": str(data.get("last_user_ts") or ""),
                "last_time": str(data.get("last_time") or data.get("saved_at") or ""),
                "preview": str(get_message_preview(messages) or "") if messages else "",
            }
        except OSError, ValueError, TypeError:
            meta = {}
        if len(_ARCHIVE_META_CACHE) >= 512:
            _ARCHIVE_META_CACHE.pop(next(iter(_ARCHIVE_META_CACHE)), None)
        _ARCHIVE_META_CACHE[path] = (st.st_mtime_ns, st.st_size, meta)
        return meta

    def _archived_rows(self) -> list[dict]:
        api = _api("session.history")
        if not api:
            return []
        try:
            read_archives = api.get("archived_with_metadata") or api["archived"]
            records = read_archives() or []
        except Exception:
            return []

        rows = []
        for record in records:
            path = str(record.get("path") or "")
            title = str(record.get("title") or "已归档会话")
            preview = str(record.get("preview") or "")
            last_user_ts = str(record.get("last_user_ts") or "")
            last_time = str(record.get("last_time") or "")
            # .jsonl.zst 的标题已由历史服务从压缩头读取，不能再按旧版纯文本 JSON 整包读取。
            if path and not path.endswith(".jsonl.zst"):
                meta = self._archive_meta(path)
                if meta:
                    title = str(meta.get("title") or title)
                    last_user_ts = str(meta.get("last_user_ts") or last_user_ts)
                    last_time = str(meta.get("last_time") or last_time)
                    preview = str(meta.get("preview") or preview)
            rows.append(
                {
                    "id": path or str(record.get("session_id") or title),
                    "path": path,
                    "title": title,
                    "desc": preview,
                    "project": str(record.get("project") or ""),
                    "branch": "",
                    "team": "",
                    "members": [],
                    "selected": False,
                    "pinned": False,
                    "state": "",
                    "meta": self._relative_time(last_user_ts or last_time),
                }
            )
        return rows

    def _data(self) -> dict:
        if self._tab == "archived":
            rows, projects = self._archived_rows(), set(self._project_names())
        else:
            rows, projects = HistoryPage._sidebar_rows(self)
        if self._tab == "history" and rows:
            projects.update(self._row_projects)
        else:
            projects.update(str(row["project"]) for row in rows if row.get("project"))
        projects = sorted(projects)
        snapshot = self._snapshot()
        project_api = _api("project.read")
        if project_api:
            try:
                current = str(project_api["current"]() or "")
                if current and current not in projects:
                    projects.append(current)
            except Exception:
                pass
        window_id = str(snapshot.get("window_id") or "")
        finder = sys.platform == "darwin"
        embedded = bool(self.context.get("embedded"))
        motion = _motion_enabled()
        history = _api("session.history") if self._tab == "history" else None
        draft_reader = history.get("pinned_draft") if history else None
        draft = draft_reader() if callable(draft_reader) else ""
        if draft != self.__dict__.get("_last_pin_draft", ""):
            self._last_pin_draft = draft
            _mark_rows_changed(self)
        section_draft = {}
        if history and callable(history.get("section_draft")):
            section_draft = self._sync_section_draft(history["section_draft"](), rows)
        # 归档页行来自归档目录现扫，不经 _history_rows 的 _mark_rows_changed：
        # 恢复/删除后 rows_version 不动，必须把行签名计入 meta_key 抬升 rev，
        # 否则宿主 refresh 与 rpc_data 回包的同 rev 快照都被前端 apply 丢弃。
        archive_signature = (
            tuple((row["id"], row["title"], row["project"], row["desc"], row["meta"]) for row in rows)
            if self._tab == "archived"
            else None
        )
        return {
            "sectionDraft": section_draft,
            "pinnedDraft": draft,
            "tab": self._tab,
            "rows": rows,
            "projects": projects,
            "preferences": dict(self._preferences),
            "windowId": window_id,
            "filter": self._filter,
            "filterAll": _FILTER_ALL,
            "finder": finder,
            "embedded": embedded,
            "motion": motion,
            "rev": _current_rev(self, projects, window_id, finder, embedded, motion, archive_signature),
        }

    @staticmethod
    def _result(ok: bool) -> dict:
        return {"ok": bool(ok)}

    def rpc_resize_columns(self, rows: list) -> dict:
        """由页面提供可见时间、按钮组和搜索栏与左侧内容的分界。"""
        setter = getattr(self._servo_view, "setResizeColumns", None)
        if callable(setter):
            width, height = self.width(), self.height()
            columns = []
            for row in rows:
                if not isinstance(row, list) or len(row) != 3 or not all(isinstance(n, int) for n in row):
                    continue
                top, bottom, inset = row
                if 0 <= top < bottom <= height and 0 < inset < width:
                    columns.append((top, bottom, inset))
            setter(tuple(columns))
        return self._result(True)

    def _hide_session_preview(self) -> None:
        if self._session_preview is not None:
            self._session_preview.hide_card()

    def _discard_view(self) -> None:
        self._hide_session_preview()
        super()._discard_view()

    def rpc_session_preview(self, row: dict | None = None, top: int = 0, bottom: int = 0) -> dict:
        """只在指针停稳后取该行的工作目录，不随整张历史列表扫描仓库。"""
        view = self._view
        if not row or not self.isVisible() or view is None or self._active_menu is not None:
            self._hide_session_preview()
            return self._result(True)
        if self._session_preview is None:
            create = _api("ui.session_preview")
            if not callable(create):
                return self._result(False)
            self._session_preview = create(self)
        key = str(row.get("id") or "")
        project = str(row.get("project") or "")
        member = self._member_lookup.get(key) or {}
        directory = str(member.get("worktree_path") or self._preview_dirs.get(key) or "")
        if project and not directory:
            roots = (_api("project.read") or {}).get("root_dirs")
            if callable(roots):
                directory = (roots([project]) or {}).get(project, "")
        payload = {
            "title": str(row.get("title") or ""),
            "project": project,
            "state": "streaming" if row.get("state") == "thinking" else row.get("state"),
            "role": str(row.get("role") or ""),
            "desc": str(row.get("desc") or ""),
            "time": str(row.get("time") or ""),
        }
        if key in _known_session_ids(self):
            try:
                read = _api("service.fox-runtime:summary")
                recent = read(key) if callable(read) else None
                if recent:
                    text = f"最近 Fox 运行 {int(recent['steps'])} 步"
                    if recent.get("missing"):
                        text += f" · {int(recent['missing'])} 类待核验"
                    payload["role"] = " · ".join(filter(None, (payload["role"], text)))
            except Exception:
                pass
        self._session_preview.show_for_row(view, top, bottom, payload, directory)
        return self._result(True)

    def rpc_run_state_rects(self, items: list | None = None, clip: dict | None = None) -> dict:
        """JS 上报的可见运行状态圆点矩形与滚动视口裁剪框（CSS px）：交覆盖层播放预渲染帧。"""
        overlay = getattr(self, "_run_state_overlay", None)
        if overlay is not None:
            overlay.set_items(items or [], clip)
        return self._result(True)

    def rpc_data(self) -> dict:
        data = self._data()
        # JS 侧立即 apply 这份快照，同样记作已下发，避免随后的 refresh 重复推送
        self.__dict__["_last_emitted_rev"] = data.get("rev")
        fronts = self.__dict__.pop("_pending_fronts", None)
        if self.__dict__.pop("_pending_edits", None) or fronts:
            self._structure_rev = data["rev"]
        _mark_pushed_state(self)
        # 队列里可能还排着更早入队的 data（refresh 的 0ms flush 尚未执行）：
        # 本次返回值已是最新快照，丢弃旧排队项，避免旧 rev 事件随后到达把列表顺序冲回去。
        bridge = getattr(self, "_bridge", None)
        if bridge is not None:
            try:
                bridge.discard("data")
            except Exception:
                pass
        return data

    def rpc_switch_tab(self, tab: str = "history") -> dict:
        if tab not in {"history", "archived"}:
            raise ValueError("未知的历史会话页签")
        self._tab = tab
        data = self._data()
        _mark_pushed_state(self)
        return data

    def rpc_filter_project(self, value: str = _FILTER_ALL) -> dict:
        self._filter = str(value or _FILTER_ALL)
        data = self._data()
        _mark_pushed_state(self)
        return data

    @staticmethod
    def _load_preferences() -> dict:
        """读取持久化的侧栏偏好（项目置顶/折叠/隐藏/别名/排序/布局/顺序）。

        旧实现只存内存 self._preferences，重启后全部回默认（项目置顶丢失）。
        """
        try:
            stored = plugin_config_store.PluginConfigStore().get(_PLUGIN_NAME, _PREF_KEY, None)
            if isinstance(stored, dict):
                return {key: value for key, value in stored.items() if key in _PREF_KEYS}
        except Exception as e:
            logger.warning(f"[history-manager] 读取侧栏偏好失败: {e}")
        return {}

    def _save_preferences(self) -> bool:
        # view.js 每次 apply(data) 都会回传整份偏好：内容未变不写盘
        if self._preferences == self._prefs_saved:
            return True
        snapshot = copy.deepcopy(self._preferences)
        try:
            ok = bool(plugin_config_store.PluginConfigStore().set_values(_PLUGIN_NAME, {_PREF_KEY: snapshot}))
            if ok:
                self._prefs_saved = snapshot
            return ok
        except Exception as e:
            logger.warning(f"[history-manager] 保存侧栏偏好失败: {e}")
            return False

    def _sync_section_draft(self, draft: dict, rows: list[dict]) -> dict:
        # 新建复用同一空白页。只在首条历史出现后写分区，切走时也检查上一份草稿。
        previous = self.__dict__.get("_last_section_draft", {})
        pending = previous or draft
        if pending and any(r["id"] == pending["id"] for r in rows):
            sections = copy.deepcopy(self._preferences.get("sections", []))
            target = next((v for v in sections if v["id"] == pending["section"]), None)
            if target and pending["id"] not in target["items"]:
                target["items"].insert(0, pending["id"])
                if not self.rpc_preferences({"sections": sections})["ok"]:
                    return previous
            if draft == pending:
                self.rpc_clear_section_draft(draft["id"])
                draft = {}
        if draft != previous:
            self._last_section_draft = draft
            _mark_rows_changed(self)
        return draft

    def rpc_new_in_section(self, section: str) -> dict:
        target = next((v for v in self._preferences.get("sections", []) if v["id"] == section), None)
        if not target:
            return self._result(False)
        projects = [key.removeprefix("project:") for key in target["items"] if key.startswith("project:")]
        project = self._filter if self._filter != _FILTER_ALL else projects[0] if len(projects) == 1 else ""
        api = _api("session.manage")
        create = api.get("new_in_section") if api else None
        return self._result(bool(callable(create) and create(project, section)))

    def rpc_clear_section_draft(self, session_id: str) -> dict:
        api = _api("session.manage")
        clear = api.get("clear_section_draft") if api else None
        return self._result(bool(callable(clear) and clear(session_id)))

    def rpc_section_name(self, name: str = "") -> dict:
        from drifox_zero.sdk import SingleInputDialog

        dialog = SingleInputDialog(
            title="编辑分区" if name else "新建分区",
            default_text=name,
            confirm_text="保存" if name else "创建",
            parent=self.window(),
        )
        names = []
        dialog.confirmed.connect(names.append)
        dialog.exec_()
        dialog.deleteLater()
        return {"name": names[0].strip() if names else "", "id": "custom:" + uuid.uuid4().hex}

    def rpc_preferences(self, values: dict | None = None) -> dict:
        if not isinstance(values, dict):
            return self._result(False)
        previous = self._preferences.copy()
        self._preferences.update({key: value for key, value in values.items() if key in _PREF_KEYS})
        ok = self._save_preferences()
        if not ok:
            self._preferences = previous
            logger.warning("[history-manager] 侧栏偏好保存失败")
        return self._result(ok)

    def rpc_place(self, session_ids: list[str], pinned: bool, project: str, values: dict) -> dict:
        """先验证整批会话，再更新真实项目/置顶状态和侧栏顺序。失败时逆序恢复。"""
        rows = {r["id"]: r for r in self._history_rows() if not r.get("team") and not r.get("temp")}
        if not session_ids or any(sid not in rows for sid in session_ids):
            return self._result(False)
        api = _api("session.history.write") or {}
        undo = []
        try:
            for sid in dict.fromkeys(session_ids):
                row = rows[sid]
                for method, old, new in (
                    ("move_to_project", row["project"], project or row["project"]),
                    ("set_pinned", bool(row.get("pinned")), pinned),
                ):
                    if old == new:
                        continue
                    if not api[method](sid, new):
                        raise RuntimeError(method)
                    undo.append((method, sid, old))
            if not self.rpc_preferences(values)["ok"]:
                raise RuntimeError("preferences")
        except Exception as exc:
            logger.warning(f"[history-manager] 移动会话失败: {exc}")
            for method, sid, old in reversed(undo):
                try:
                    if not api[method](sid, old):
                        logger.error(f"[history-manager] 恢复 {method} 失败")
                except Exception:
                    logger.exception("[history-manager] 无法恢复会话位置")
            return self._result(False)
        finally:
            if undo:
                self._rows_cache_key = None
        if project and self._filter != _FILTER_ALL:
            self._filter = project
        return self._result(True)

    def rpc_new_session(self, project: str = "") -> dict:
        """新建会话：非当前项目先切项目再新建，当前项目直接走纯新建。

        同项目不能走 project.write.switch——宿主 _on_project_selected 没有
        同项目幂等短路，每次都新建会话并重建欢迎卡片；行内「新建会话」在
        当前项目上连点会表现为欢迎卡片反复刷新。
        """
        project = str(project or "").strip()
        # 行内按钮明确指定项目。顶部入口只有在单项目筛选下才覆盖窗口当前项目。
        if not project:
            filtered = getattr(self, "_filter", None)
            target = filtered.strip() if isinstance(filtered, str) else ""
            if target != _FILTER_ALL:
                project = target
        if project:
            read = _api("project.read")
            getter = read.get("current") if read else None
            current = ""
            if callable(getter):
                try:
                    current = str(getter() or "").strip()
                except Exception:
                    current = ""
            if project != current:
                api = _api("project.write")
                switch = api.get("switch") if api else None
                return self._result(bool(callable(switch) and switch(project)))
        api = _api("session.manage")
        return self._result(bool(api and api["new"]()))

    def rpc_new_pinned(self) -> dict:
        api = _api("session.manage")
        create = api.get("new_pinned") if api else None
        project = "" if self._filter == _FILTER_ALL else self._filter
        return self._result(bool(callable(create) and create(project)))

    def rpc_cancel_draft_pin(self, session_id: str = "") -> dict:
        api = _api("session.manage")
        cancel = api.get("cancel_draft_pin") if api else None
        return self._result(bool(callable(cancel) and cancel(session_id)))

    def rpc_new_temp_session(self) -> dict:
        """新建临时会话：进入空白草稿并切到临时态（不落盘、不进历史）。"""
        api = _api("session.manage")
        fn = api.get("new_temp") if api else None
        return self._result(bool(callable(fn) and fn()))

    def rpc_close_temp(self, session_id: str = "") -> dict:
        """关闭临时会话（不落盘）：从窗口内存移除；当前会话则回到空白临时页。"""
        api = _api("session.manage")
        fn = api.get("close_temp") if api else None
        return self._result(bool(callable(fn) and fn(session_id)))

    def rpc_select(self, session_id: str = "", message_id: str = "", rev: int | None = None) -> dict:
        if rev is None:
            return HistoryPage._select(self, session_id, message_id)
        was_selecting = self.__dict__.get("_selecting", False)
        self._selecting = True
        try:
            result = self._select(session_id, message_id)
        finally:
            self._selecting = was_selecting
        if result["ok"]:
            update = _history_update(self, self._data(), rev)
            if update:
                event, payload = update
                result[event] = payload
        else:
            self.refresh()
        return result

    def _select(self, session_id: str, message_id: str) -> dict:
        if not session_id:
            return self._result(False)
        member = self._member_lookup.get(session_id)
        if member is not None:
            api = _api("team.session")
            select = api.get("enter_member") if api else None
            target = member
        else:
            api = _api("session.manage")
            select = (api.get("request_select") or api.get("select")) if api else None
            target = session_id
        if not callable(select):
            return self._result(False)
        try:
            selected = bool(select(target, message_id=message_id))
        except TypeError:
            # 兼容不支持消息定位的旧 provider。
            selected = bool(select(target))
        if selected:
            # 导航请求被拒绝时，保留目标未读点和当前会话的手动标记。
            unread = self.__dict__.setdefault("_unread", set())
            unread.discard(session_id)
            if member and (member_sid := member.get("session_id")):
                unread.discard(str(member_sid))
            self.__dict__.pop("_manual_unread_current", None)
        return self._result(selected)

    def rpc_search_content(self, query: str = "", request_id: str = "") -> dict:
        """Search visible history transcripts asynchronously and return message locators."""
        jobs = self.__dict__.setdefault("_content_search_jobs", {})
        lock = self.__dict__.setdefault("_content_search_lock", threading.Lock())
        if request_id:
            with lock:
                job = jobs.get(request_id)
                if job is None:
                    return {"done": True, "results": []}
                if job["task"].cancelled():
                    jobs.pop(request_id, None)
                    return {"done": True, "results": []}
                if not job["done"]:
                    return {"done": False, "request_id": request_id}
                jobs.pop(request_id, None)
                response = {"done": True, "results": job["results"]}
                if job.get("failed"):
                    response["failed"] = True
                return response
        with lock:
            for job in jobs.values():
                if not job["done"]:
                    job["task"].cancel()
            jobs.clear()
        term = str(query or "").strip()
        if len(term) < 3 or self._tab != "history":
            return {"done": True, "results": []}
        api = _api("session.history")
        search = api.get("search_content") if api else None
        if not callable(search):
            return {"done": True, "results": []}
        # 与侧栏可见范围一致，避免隐藏项目占满前 100 个正文命中名额。
        hidden = set(self._preferences.get("hidden") or [])
        session_ids = []
        for row in self._history_rows():
            project = str(row.get("project") or "")
            if row.get("temp") or self._filter not in (_FILTER_ALL, project):
                continue
            if self._filter == _FILTER_ALL and project in hidden:
                continue
            session_id = str(row.get("session_id") or "")
            if session_id:
                session_ids.append(session_id)
            session_ids.extend(
                str(member.get("session_id") or "") for member in row.get("members") or [] if member.get("session_id")
            )
        token = uuid.uuid4().hex

        def run_search(handle) -> None:
            failed = False
            try:
                results = search(term, session_ids=session_ids, limit=100, is_cancelled=handle.cancelled) or []
            except Exception as exc:  # noqa: BLE001 - content search must not break the history pane
                logger.warning(f"[history-manager] 正文搜索失败: {exc}")
                failed = True
                results = []
            with lock:
                current = jobs.get(token)
                if current is not None:
                    current["failed"] = failed
                    current["results"] = results
                    current["done"] = True

        try:
            tasks = self.__dict__.get("_content_search_pool")
            if tasks is None:
                pool = pool_for(_PLUGIN_NAME, surface="ui")
                if pool is None:
                    raise RuntimeError("能力池未就绪")
                tasks = self._content_search_pool = pool.branch("task.background", owner=self)
            with lock:
                task = tasks["task.background"](run_search, name="DriFoxHistorySearch", key="content")
                jobs[token] = {"done": False, "results": [], "task": task}
        except (KeyError, PermissionError, RuntimeError) as exc:
            logger.warning(f"[history-manager] 无法启动正文搜索: {exc}")
            return {"done": True, "results": [], "failed": True}
        return {"done": False, "request_id": token}

    def rpc_mark_read(self, session_ids: list, read: bool = True) -> dict:
        """只更新本页已有会话，与后台任务完成产生的未读点共用一份状态。"""
        known = _known_session_ids(self)
        ids = {sid for sid in session_ids if sid in known}
        if not ids:
            return self._result(False)
        if read:
            self._unread.difference_update(ids)
            self._pending_finished.difference_update(ids)
            if self.__dict__.get("_manual_unread_current") in ids:
                self.__dict__.pop("_manual_unread_current", None)
        else:
            self._unread.update(ids)
            current = self._snapshot().get("session_id")
            if current in ids:
                self._manual_unread_current = current
        self._emit_state_refresh()
        return self._result(True)

    def rpc_rename(self, session_id: str = "") -> dict:
        from drifox_zero.sdk import SingleInputDialog

        row = next((r for r in self._history_rows() if r["id"] == session_id), None)
        if not row or row.get("team") or row.get("temp"):
            return self._result(False)
        dialog = SingleInputDialog(
            title="重命名会话", default_text=row["title"], confirm_text="保存", parent=self.window()
        )
        titles = []
        dialog.confirmed.connect(titles.append)
        dialog.exec_()
        dialog.deleteLater()
        title = titles[0].strip() if titles else ""
        if not title or title == row["title"]:
            return self._result(True)
        api = _api("session.history.write")
        rename = api.get("rename") if api else None
        return self._result(bool(callable(rename) and rename(session_id, title)))

    def rpc_pin(self, session_id: str = "", pinned: bool = False) -> dict:
        api = _api("session.history.write")
        ok = bool(api and api["set_pinned"](session_id, pinned))
        if not ok:
            logger.warning(
                f"[history-manager] 会话置顶失败 session={session_id[:8]}... pinned={pinned} "
                f"api={'有' if api else '无'}"
            )
        return self._result(ok)

    def rpc_move(self, session_id: str = "", project: str = "") -> dict:
        api = _api("session.history.write")
        return self._result(bool(api and api["move_to_project"](session_id, project)))

    def rpc_archive_section(self, section: str) -> dict:
        """只归档当前范围内、归属此分区的普通空闲会话，不跨入其他分区。"""
        sections = self._preferences.get("sections", [])
        target = next((v for v in sections if v["id"] == section), None)
        api = _api("session.history.write")
        if not target or not api:
            return self._result(False)
        direct = {key: v["id"] for v in sections for key in v["items"]}
        hidden = set(self._preferences["hidden"])
        pinned = set(self._preferences["pinned"])

        def eligible():
            for row in self._history_rows():
                project = row["project"]
                if self._filter != _FILTER_ALL and self._filter != project:
                    continue
                if self._filter == _FILTER_ALL and project in hidden:
                    continue
                if row["pinned"] or row["team"] or row.get("temp") or row["state"] not in ("", "error"):
                    continue
                parent = None if project in pinned else direct.get("project:" + project)
                if direct.get(row["id"], parent) == section:
                    yield row["id"]

        ids = list(eligible())
        if not ids:
            QMessageBox.information(self, "归档聊天", "当前分区没有可归档的普通会话。")
            return self._result(True)
        answer = QMessageBox.question(
            self,
            "归档聊天",
            f"归档“{target['name']}”中当前筛选范围内的 {len(ids)} 条普通会话？包含分区内项目的会话，"
            "跳过运行中、等待回答和团队会话。可在已归档中恢复。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return self._result(True)
        # 确认期间状态可能变化，不能把刚开始执行的会话纳入归档。
        allowed = set(eligible())
        failed = sum(1 for sid in ids if sid in allowed and not api["archive"](sid))
        if failed:
            QMessageBox.warning(self, "归档聊天", f"有 {failed} 条会话归档失败。")
        return self._result(True)

    def rpc_archive(self, session_id: str = "") -> dict:
        api = _api("session.history.write")
        return self._result(bool(api and api["archive"](session_id)))

    def rpc_team(self, action: str = "", run_id: str = "") -> dict:
        api = _api("team.session")
        fn = api.get(action) if api else None
        return self._result(bool(callable(fn) and fn(run_id)))

    def rpc_restore(self, path: str = "") -> dict:
        api = _api("session.history.write")
        ok = bool(api and api["restore"](path, notify=False))
        if ok:
            _mark_rows_changed(self)
            self.refresh()
        return self._result(ok)

    def rpc_delete_archived(self, path: str = "") -> dict:
        api = _api("session.history.write")
        ok = bool(api and api["delete_archived"](path))
        if ok:
            _mark_rows_changed(self)
            self.refresh()
        return self._result(ok)

    def rpc_import_sessions(self) -> dict:
        api = _api("session.history.write")
        if not api:
            return self._result(False)
        paths, _ = QFileDialog.getOpenFileNames(self, "导入会话", "", "会话 JSON (*.json);;所有文件 (*)")
        return self._result(all(bool(api["import"](path)) for path in paths) if paths else True)

    def _update_project_placement(self, project: str, new_name: str = "") -> None:
        key = "project:" + project
        replacement = "project:" + new_name
        orders = self._preferences.get("orders", {})
        order = orders.pop(key, None)
        if new_name and order is not None:
            orders[replacement] = order
        for group, field in [(self._preferences, "pinOrder")] + [
            (section, "items") for section in self._preferences.get("sections", [])
        ]:
            if key in group.get(field, []):
                group[field] = [replacement if k == key else k for k in group[field] if new_name or k != key]

    def rpc_project(self, action: str = "", project: str = "") -> dict:
        if action == "edit":
            api = _api("project.write")
            edit = api.get("edit") if api else None
            new_name = edit(project) if callable(edit) else None
            if not new_name:
                return self._result(False)
            if new_name != project:
                self._update_project_placement(project, new_name)
                for key in ("pinned", "folded", "hidden", "order"):
                    self._preferences[key] = [new_name if item == project else item for item in self._preferences[key]]
                aliases = dict(self._preferences.get("aliases") or {})
                aliases.pop(project, None)
                self._preferences["aliases"] = aliases
                if self._filter == project:
                    self._filter = new_name
                self._save_preferences()
            return self._result(True)
        if action == "delete_project":
            return self._delete_project(project)
        if action == "archive_chats":
            return self._archive_project_chats(project)
        if action == "copy_path":
            return self._copy_project_path(project)
        api = _api("project.write")
        fn = api.get(action) if api else None
        if not callable(fn):
            return self._result(False)
        result = fn() if action in {"pick_folder", "import_archive"} else fn(project)
        return self._result(bool(result))

    def _copy_project_path(self, project: str) -> dict:
        """复制项目根目录到剪贴板，回传路径供前端提示。"""
        if not project:
            return self._result(False)
        api = _api("project.read")
        root_dirs = {}
        if api:
            try:
                root_dirs = api["root_dirs"]([project]) or {}
            except Exception as e:
                logger.warning(f"[HistoryPage] 读取项目根目录失败: {e}")
        path = str(root_dirs.get(project) or "")
        if not path:
            return self._result(False)
        try:
            from PyQt5.QtWidgets import QApplication

            QApplication.clipboard().setText(path)
        except Exception as e:
            logger.warning(f"[HistoryPage] 复制项目路径失败: {e}")
            return self._result(False)
        return {"ok": True, "path": path}

    def _delete_project(self, project: str) -> dict:
        """删除项目：确认后删除项目及其会话，并清理侧栏偏好。"""
        if not project:
            return self._result(False)
        from drifox_zero.sdk import ConfirmDialog

        history = _api("session.history")
        rows = []
        if history:
            try:
                rows = history["list"](project) or []
            except Exception:
                rows = []
        count = len(rows)
        content = (
            f"将永久删除项目「{project}」及其 {count} 条会话，此操作不可恢复。"
            if count
            else f"将永久删除项目「{project}」，此操作不可恢复。"
        )
        confirmed = []
        dialog = ConfirmDialog(
            title="删除项目",
            content=content,
            confirm_text="删除",
            cancel_text="取消",
            parent=self.window(),
        )
        dialog.confirmed.connect(lambda: confirmed.append(True))
        dialog.exec_()
        if not confirmed:
            return self._result(True)
        api = _api("project.write")
        delete = api.get("delete") if api else None
        if not callable(delete) or not delete(project):
            return self._result(False)
        self._update_project_placement(project)
        for key in ("pinned", "folded", "hidden", "order"):
            self._preferences[key] = [item for item in self._preferences[key] if item != project]
        aliases = dict(self._preferences.get("aliases") or {})
        aliases.pop(project, None)
        self._preferences["aliases"] = aliases
        if self._filter == project:
            self._filter = _FILTER_ALL
        self._save_preferences()
        return self._result(True)

    def _archive_project_chats(self, project: str) -> dict:
        if not project:
            return self._result(False)
        history = _api("session.history")
        write = _api("session.history.write")
        teams = _api("team.session")
        if not history or not write:
            return self._result(False)
        rows = history["list"](project, True) or []
        if not rows:
            return self._result(True)
        answer = QMessageBox.question(
            self,
            "归档项目会话",
            f"将归档“{project}”中的 {len(rows)} 条会话，是否继续？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return self._result(True)
        ok = True
        for row in rows:
            run_id = str(row.get("team_run_id") or "")
            if run_id and teams:
                ok = bool(teams["archive"](run_id)) and ok
            else:
                ok = bool(write["archive"](str(row.get("session_id") or ""))) and ok
        return self._result(ok)

    def rpc_menu(self, id: int, x: float, y: float, width: int, items: list) -> None:
        del width
        from .tree_menu import PickerPopup, build_menu

        # exec_ 开了嵌套事件循环，切标签/连续右键时旧菜单可能还开着又进来一次。
        # 先把上一个菜单关掉，让它的 exec_ 返回；旧调用靠 token 比对放弃回传，
        # 否则旧菜单被抢占后仍会 emit 一次过期的 menu-choice。
        previous = self._active_menu
        if previous is not None:
            try:
                previous.close()
            except RuntimeError:
                pass
        menu = build_menu(self, items)
        self._active_menu = menu
        view = self.view
        point = view.mapToGlobal(QPoint(round(x), round(y))) if view else self.mapToGlobal(QPoint(0, 0))
        index = None
        final_menu = menu
        if isinstance(menu, PickerPopup):
            menu.exec_(point)
            index = menu.picked_index
        else:
            chosen = menu.exec_(point)
            index = getattr(menu, "picked_index", None)
            if index is None and chosen is not None:
                index = chosen.data()
            pending = getattr(menu, "pending_entries", None)
            if pending:
                # QMenu 里的超长条目被点击：收掉菜单，改为独立浮层承接（可搜索 + IME）
                popup = PickerPopup(pending, self)
                anchor = getattr(menu, "pending_point", None) or point
                final_menu = popup
                self._active_menu = popup
                popup.exec_(anchor)
                index = popup.picked_index
        # 只有当前菜单自己的选择才回传；被新菜单抢占的那次直接丢弃。
        if self._active_menu is not final_menu:
            return
        self._active_menu = None
        if index is not None:
            self.emit("menu-choice", {"id": id, "index": int(index)})

    def rpc_close(self) -> dict:
        self.closed.emit()
        self.hide()
        return self._result(True)
