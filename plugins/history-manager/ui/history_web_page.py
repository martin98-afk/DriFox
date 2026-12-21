# -*- coding: utf-8 -*-
"""历史会话 Web 页面及其宿主能力适配。"""

from __future__ import annotations

import copy
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from loguru import logger
from PyQt5.QtCore import QPoint, QTimer, pyqtSignal
from PyQt5.QtWidgets import QFileDialog, QMessageBox

from app.plugins.sdk import caps_for, format_relative_time, get_message_preview

from .run_state_overlay import RunStateOverlay
from .webui import WebUIPage


_FILTER_ALL = "__all__"
_PLUGIN_NAME = "history-manager"
_PREF_KEY = "preferences"
_PREF_KEYS = {"pinned", "folded", "hidden", "aliases", "sort", "layout", "order", "collapsed"}
# 运行状态聚合优先级：等待回答 > 出错 > 输出中 > 思考中
_STATE_PRIORITY = {"question": 4, "error": 3, "streaming": 2, "thinking": 1}
# 相对时间按分钟桶缓存：一次刷新遍历全部行，同一分钟内的重复刷新不再逐行解析时间
_RELATIVE_TIME_CACHE: dict[tuple[str, int], str] = {}
# 归档文件元数据缓存：path → (mtime_ns, size, meta)，避免每次刷新重读整个归档 JSON
_ARCHIVE_META_CACHE: dict[str, tuple[int, int, dict]] = {}


def _api(capability: str):
    try:
        return caps_for(capability)
    except Exception:
        return None


class HistoryPage(WebUIPage):
    """项目树历史页，前端由 view.js/view.css 渲染。"""

    # 项目树是高频返回页面，窗口最小化或暂时切页时多保留一会儿，避免重启 Servo 后白屏。
    _VIEW_RETENTION_MS = 120_000

    closed = pyqtSignal()

    def __init__(self, parent=None, context: dict | None = None):
        self.context = context or {}
        self._tab = "history"
        self._filter = _FILTER_ALL
        self._preferences: dict[str, Any] = {
            "pinned": [], "folded": [], "hidden": [], "aliases": {}, "sort": "recent", "layout": "group",
            "order": [], "collapsed": [],
        }
        self._preferences.update(self._load_preferences())
        self._prefs_saved = copy.deepcopy(self._preferences)
        self._member_lookup: dict[str, dict] = {}
        self._last_states: dict[str, str] = {}
        self._rows_cache: tuple[list[dict], list[str], list[list[str]], list[str]] | None = None
        self._rows_cache_key: str | None = None
        self._rows_cache_records: list[dict] | None = None
        self._activity_subscribed = False
        self._states_subscribed = False
        self._state_timer = None
        super().__init__(parent)
        # QTimer 必须在 QObject 基类构造之后创建（PyQt 子对象 parent 校验）
        self._state_timer = QTimer(self)
        self._state_timer.setSingleShot(True)
        self._state_timer.setInterval(120)
        self._state_timer.timeout.connect(self._emit_state_refresh)
        # 运行状态圆点的呼吸/旋转动画：Qt 透明覆盖层播放预渲染帧（见 run_state_overlay.py）
        self._run_state_overlay = RunStateOverlay(self)
        self._sync_run_state_overlay()

    @property
    def card(self):
        return self

    def build(self) -> None:
        self._subscribe_activity()
        self.emit("data", self._data())

    def _subscribe_activity(self) -> None:
        """订阅跨窗口对话活动与活动表状态：运行状态变化时刷新行上的状态标识（节流）。"""
        api = _api("conversation.activity")
        if not api:
            return
        if not self._activity_subscribed:
            subscribe = api.get("subscribe")
            if callable(subscribe):
                try:
                    self._activity_subscribed = bool(subscribe(self._on_activity))
                except Exception:
                    self._activity_subscribed = False
        if not self._states_subscribed:
            subscribe_states = api.get("subscribe_states")
            if callable(subscribe_states):
                try:
                    self._states_subscribed = bool(subscribe_states(self._on_activity))
                except Exception:
                    self._states_subscribed = False

    def _on_activity(self, _payload=None) -> None:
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
        states = self._runtime_states()
        if states == self._last_states:
            return
        self._last_states = states
        cached = self._rows_cache
        if cached is None or self._rows_cache_key is None:
            self.emit("data", self._data())
            return
        # 增量推送：只发状态变化的行/成员，不再每次状态变化都重传全量 rows（200KB+）
        rows, row_sids, member_sids, _times = cached
        row_states: dict[str, str] = {}
        member_states: dict[str, str] = {}
        for index, row in enumerate(rows):
            sid = row_sids[index]
            m_states = [states.get(msid, "") for msid in member_sids[index] if msid]
            row_state = states.get(sid, "")
            if row["team"]:
                row_state = self._dominant_state(m_states) or row_state
            if row["state"] != row_state:
                row["state"] = row_state
                row_states[row["id"]] = row_state
            members = row["members"]
            sids = member_sids[index]
            for m_index, member in enumerate(members):
                msid = sids[m_index] if m_index < len(sids) else ""
                m_state = states.get(msid, "") if msid else ""
                if member["state"] != m_state:
                    member["state"] = m_state
                    member_states[member["id"]] = m_state
        if row_states or member_states:
            self.emit("state", {"rows": row_states, "members": member_states})

    def _sync_run_state_overlay(self) -> None:
        """覆盖层与页面同尺寸并置顶（view 重建 / 页面尺寸变化后调用）。"""
        overlay = getattr(self, "_run_state_overlay", None)
        if overlay is None:
            return
        overlay.setGeometry(self.rect())
        overlay.raise_()

    def _create_view(self) -> None:
        # view 重建会重新 addWidget 到布局尾部，须把覆盖层再抬到最上
        super()._create_view()
        self._sync_run_state_overlay()

    def resizeEvent(self, event):  # noqa: N802 - Qt 回调
        super().resizeEvent(event)
        self._sync_run_state_overlay()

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

    def hideEvent(self, event):  # noqa: N802 - Qt 回调
        overlay = getattr(self, "_run_state_overlay", None)
        if overlay is not None:
            overlay.pause()
        super().hideEvent(event)

    def refresh_style(self) -> None:
        super().refresh_style()
        overlay = getattr(self, "_run_state_overlay", None)
        if overlay is not None:
            overlay.refresh_theme()

    @staticmethod
    def _runtime_states() -> dict[str, str]:
        """当前各会话的运行状态：session_id → streaming/thinking/question/error。

        数据源 conversation.activity.sessions()（存活窗口当前会话）与
        states()（ConversationService 活动表，含已切走后仍在后台运行的会话）；
        idle 不收录（无标识）。
        """
        api = _api("conversation.activity")
        if not api:
            return {}
        out: dict[str, str] = {}
        sessions = api.get("sessions")
        if callable(sessions):
            try:
                rows = sessions() or []
            except Exception:
                rows = []
            for row in rows:
                sid = str(row.get("session_id") or "")
                state = str(row.get("state") or "")
                if sid and state and state != "idle":
                    out[sid] = state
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
        self.emit("data", self._data())

    def refresh_data(self) -> None:
        self.refresh()

    def show_card(self) -> None:
        self.setVisible(True)
        self.refresh()

    def set_opacity(self, opacity: float) -> None:
        try:
            self.setWindowOpacity(max(0.0, min(1.0, float(opacity))))
        except (RuntimeError, TypeError, ValueError):
            pass

    def open_project_selector(self) -> None:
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
        if len(_RELATIVE_TIME_CACHE) >= 4096:
            # 只淘汰最旧一条（dict 保持插入序）：清空全表会让下一次刷新全量重算
            _RELATIVE_TIME_CACHE.pop(next(iter(_RELATIVE_TIME_CACHE)), None)
        _RELATIVE_TIME_CACHE[key] = out
        return out

    @staticmethod
    def _branch(path: str) -> str:
        return os.path.basename(path.rstrip("/\\\\")) if path else ""

    def _history_rows(self) -> list[dict]:
        api = _api("session.history")
        if not api:
            return []
        try:
            records = api["list"](None, True) or []
        except Exception:
            return []

        current_id = str(self._snapshot().get("session_id") or "")
        states = self._runtime_states()
        self._last_states = states
        # 骨架缓存：records 未变（同一批轻量 dict 对象）且当前会话未变时复用 rows，
        # 只就地更新 state/selected/meta，省掉每次刷新重建 700+ 行 dict 的开销。
        # 契约：HistoryManager 任何字段变更都会 _mark_cache_dirty 清空轻量缓存，
        # 下次 get_history_list 重建新 dict（身份必变）；若上游改成原地改字段，
        # 这里会误命中旧骨架——改上游时必须同步改成内容指纹判定。
        prev_records = self._rows_cache_records
        same_records = (
            prev_records is not None
            and len(prev_records) == len(records)
            and all(a is b for a, b in zip(prev_records, records))
        )
        cached = self._rows_cache
        if cached is not None and same_records and self._rows_cache_key == current_id:
            rows, row_sids, member_sids, times = cached
            for index, row in enumerate(rows):
                sid = row_sids[index]
                m_states = [states.get(msid, "") for msid in member_sids[index] if msid]
                row_state = states.get(sid, "")
                if row["team"]:
                    row_state = self._dominant_state(m_states) or row_state
                if row["state"] != row_state:
                    row["state"] = row_state
                members = row["members"]
                sids = member_sids[index]
                for m_index, member in enumerate(members):
                    msid = sids[m_index] if m_index < len(sids) else ""
                    m_state = states.get(msid, "") if msid else ""
                    if member["state"] != m_state:
                        member["state"] = m_state
                row["meta"] = self._relative_time(times[index])
            return rows
        self._member_lookup.clear()
        rows = []
        row_sids = []
        member_sids = []
        times = []
        for record in records:
            project = str(record.get("project") or "默认项目")
            run_id = str(record.get("team_run_id") or "")
            members = []
            member_states = []
            sids = []
            selected = str(record.get("session_id") or "") == current_id
            for member in record.get("members") or []:
                sid = str(member.get("session_id") or "")
                name = str(member.get("agent_name") or member.get("title") or "团队成员")
                key = sid or "team-member:" + ":".join(
                    (run_id, str(member.get("window_id") or ""), name)
                )
                self._member_lookup[key] = dict(member)
                state = states.get(sid, "") if sid else ""
                member_states.append(state)
                sids.append(sid)
                members.append({"id": key, "name": name, "title": str(member.get("title") or ""), "state": state})
                selected = selected or bool(sid and sid == current_id)
            row_state = states.get(str(record.get("session_id") or ""), "")
            if run_id:
                row_state = self._dominant_state(member_states) or row_state
            row_sids.append(str(record.get("session_id") or ""))
            member_sids.append(sids)
            last_time = str(record.get("last_time") or "")
            times.append(last_time)
            rows.append({
                "id": f"{run_id}:{project}" if run_id else str(record.get("session_id") or ""),
                "title": str(record.get("team_name") or record.get("title") or "未命名会话"),
                "desc": str(record.get("preview") or ""),
                "project": project,
                "branch": self._branch(str(record.get("worktree_path") or "")),
                "team": run_id,
                "members": members,
                "selected": selected,
                "pinned": bool(record.get("pinned", False)),
                "state": row_state,
                "meta": self._relative_time(last_time),
            })
        self._rows_cache = (rows, row_sids, member_sids, times)
        self._rows_cache_key = current_id
        self._rows_cache_records = list(records)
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
                "last_time": str(data.get("last_time") or data.get("saved_at") or ""),
                "preview": str(get_message_preview(messages) or "") if messages else "",
            }
        except (OSError, ValueError, TypeError):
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
            records = api["archived"]() or []
        except Exception:
            return []

        rows = []
        for record in records:
            path = str(record.get("path") or "")
            title = str(record.get("title") or "已归档会话")
            preview = ""
            last_time = str(record.get("last_time") or "")
            if path:
                meta = self._archive_meta(path)
                if meta:
                    title = str(meta.get("title") or title)
                    last_time = str(meta.get("last_time") or last_time)
                    preview = str(meta.get("preview") or "")
            rows.append({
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
                "meta": self._relative_time(last_time),
            })
        return rows

    def _data(self) -> dict:
        rows = self._archived_rows() if self._tab == "archived" else self._history_rows()
        projects = self._project_names()
        projects.extend(
            str(row.get("project") or "") for row in rows
            if row.get("project") and row.get("project") not in projects
        )
        projects = sorted(set(projects))
        snapshot = self._snapshot()
        project_api = _api("project.read")
        if project_api:
            try:
                current = str(project_api["current"]() or "")
                if current and current not in projects:
                    projects.append(current)
            except Exception:
                pass
        return {
            "tab": self._tab,
            "rows": rows,
            "projects": projects,
            "preferences": dict(self._preferences),
            "windowId": str(snapshot.get("window_id") or ""),
            "filter": self._filter,
            "filterAll": _FILTER_ALL,
            "finder": sys.platform == "darwin",
            "embedded": bool(self.context.get("embedded")),
        }

    @staticmethod
    def _result(ok: bool) -> dict:
        return {"ok": bool(ok)}

    def rpc_run_state_rects(self, items: list | None = None) -> dict:
        """JS 上报的可见运行状态圆点矩形（视口 CSS px）：交覆盖层播放预渲染帧。"""
        overlay = getattr(self, "_run_state_overlay", None)
        if overlay is not None:
            overlay.set_items(items or [])
        return self._result(True)

    def rpc_data(self) -> dict:
        return self._data()

    def rpc_switch_tab(self, tab: str = "history") -> dict:
        if tab not in {"history", "archived"}:
            raise ValueError("未知的历史会话页签")
        self._tab = tab
        return self._data()

    def rpc_filter_project(self, value: str = _FILTER_ALL) -> dict:
        self._filter = str(value or _FILTER_ALL)
        return self._data()

    @staticmethod
    def _load_preferences() -> dict:
        """读取持久化的侧栏偏好（项目置顶/折叠/隐藏/别名/排序/布局/顺序）。

        旧实现只存内存 self._preferences，重启后全部回默认（项目置顶丢失）。
        """
        try:
            from app.plugins.managers.plugin_config_store import PluginConfigStore

            stored = PluginConfigStore().get(_PLUGIN_NAME, _PREF_KEY, None)
            if isinstance(stored, dict):
                return {key: value for key, value in stored.items() if key in _PREF_KEYS}
        except Exception as e:
            logger.warning(f"[history-manager] 读取侧栏偏好失败: {e}")
        return {}

    def _save_preferences(self) -> bool:
        # view.js 每次 apply(data) 都会回传整份偏好：内容未变不写盘
        snapshot = copy.deepcopy(self._preferences)
        if snapshot == self._prefs_saved:
            return True
        try:
            from app.plugins.managers.plugin_config_store import PluginConfigStore

            ok = bool(PluginConfigStore().set_values(_PLUGIN_NAME, {_PREF_KEY: snapshot}))
            if ok:
                self._prefs_saved = snapshot
            return ok
        except Exception as e:
            logger.warning(f"[history-manager] 保存侧栏偏好失败: {e}")
            return False

    def rpc_preferences(self, values: dict | None = None) -> dict:
        if not isinstance(values, dict):
            return self._result(False)
        self._preferences.update({key: value for key, value in values.items() if key in _PREF_KEYS})
        ok = self._save_preferences()
        if not ok:
            logger.warning(f"[history-manager] 侧栏偏好保存失败: {self._preferences}")
        return self._result(ok)

    def rpc_new_session(self, project: str = "") -> dict:
        """新建会话：非当前项目先切项目再新建，当前项目直接走纯新建。

        同项目不能走 project.write.switch——宿主 _on_project_selected 没有
        同项目幂等短路，每次都新建会话并重建欢迎卡片；行内「新建会话」在
        当前项目上连点会表现为欢迎卡片反复刷新。
        """
        project = str(project or "").strip()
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

    def rpc_select(self, session_id: str = "") -> dict:
        if not session_id:
            return self._result(False)
        member = self._member_lookup.get(session_id)
        if member is not None:
            api = _api("team.session")
            selected = bool(api and api["enter_member"](member))
        else:
            api = _api("session.manage")
            selected = bool(api and api["select"](session_id))
        return self._result(selected)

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

    def rpc_archive(self, session_id: str = "") -> dict:
        api = _api("session.history.write")
        return self._result(bool(api and api["archive"](session_id)))

    def rpc_team(self, action: str = "", run_id: str = "") -> dict:
        api = _api("team.session")
        fn = api.get(action) if api else None
        return self._result(bool(callable(fn) and fn(run_id)))

    def rpc_restore(self, path: str = "") -> dict:
        api = _api("session.history.write")
        return self._result(bool(api and api["restore"](path)))

    def rpc_delete_archived(self, path: str = "") -> dict:
        api = _api("session.history.write")
        return self._result(bool(api and api["delete_archived"](path)))

    def rpc_import_sessions(self) -> dict:
        api = _api("session.history.write")
        if not api:
            return self._result(False)
        paths, _ = QFileDialog.getOpenFileNames(
            self, "导入会话", "", "会话 JSON (*.json);;所有文件 (*)"
        )
        return self._result(all(bool(api["import"](path)) for path in paths) if paths else True)

    def rpc_project(self, action: str = "", project: str = "") -> dict:
        if action == "alias":
            from app.plugins.sdk import SingleInputDialog

            value = ""

            def _on_confirmed(text: str):
                nonlocal value
                value = text

            dialog = SingleInputDialog(
                title="重命名项目",
                hint="输入新的项目名称",
                placeholder="项目名称",
                default_text=project,
                confirm_text="重命名",
                cancel_text="取消",
                parent=self.window(),
            )
            dialog.confirmed.connect(_on_confirmed)
            dialog.exec_()
            new_name = value.strip()
            if new_name and new_name != project:
                api = _api("project.write")
                rename = api.get("rename") if api else None
                if not callable(rename) or not rename(project, new_name):
                    return self._result(False)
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
        api = _api("project.write")
        fn = api.get(action) if api else None
        if not callable(fn):
            return self._result(False)
        result = fn() if action in {"pick_folder", "import_archive"} else fn(project)
        return self._result(bool(result))

    def _delete_project(self, project: str) -> dict:
        """删除项目：确认后删除项目及其会话，并清理侧栏偏好。"""
        if not project:
            return self._result(False)
        from app.plugins.sdk import ConfirmDialog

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
            self, "归档项目会话",
            f"将归档“{project}”中的 {len(rows)} 条会话，是否继续？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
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

        menu = build_menu(self, items)
        view = self.view
        point = view.mapToGlobal(QPoint(round(x), round(y))) if view else self.mapToGlobal(QPoint(0, 0))
        index = None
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
                popup.exec_(anchor)
                index = popup.picked_index
        if index is not None:
            self.emit("menu-choice", {"id": id, "index": int(index)})

    def rpc_close(self) -> dict:
        self.closed.emit()
        self.hide()
        return self._result(True)
