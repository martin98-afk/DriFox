# -*- coding: utf-8 -*-
"""
TeamManager — 多窗口团队协作管理（任务邮件版）

基于文件邮箱的任务分发系统。

数据结构：~/.drifox/teams/{team_name}/
  team.json              — 团队元信息 + 成员列表
  mailboxes/{window_id}/ — 每个成员的消息邮箱（JSON 文件）
"""

from copy import deepcopy
import hashlib
import json
import os
import shutil
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger

from .permissions import TeamPermissions


def check_team_member(backend_or_window_id) -> bool:
    """检查窗口是否是团队成员（共用函數，供 ToolResources / 运行时 調用）

    Args:
        backend_or_window_id: ChatBackend 实例或 window_id 字串

    Returns:
        True 若該窗口已加入團隊
    """
    try:
        if isinstance(backend_or_window_id, str):
            wid = backend_or_window_id
        else:
            wid = getattr(backend_or_window_id, "_window_id", None)
        if not wid:
            return False
        return TeamManager.get_instance().is_team_member(wid)
    except Exception:
        return False

# ── 会话级团队身份（团队会话化：成员身份 = session_id，身份随会话 metadata 走）──

def session_team_meta(session) -> Dict[str, str]:
    """读取会话的团队身份：{"run_id", "name", "agent"}；普通会话返回空 dict。"""
    meta = getattr(session, "metadata", None)
    if not isinstance(meta, dict):
        return {}
    team = meta.get("team")
    if not isinstance(team, dict):
        return {}
    run_id = str(team.get("run_id") or "")
    if not run_id:
        return {}
    return {
        "run_id": run_id,
        "name": str(team.get("name") or ""),
        "agent": str(team.get("agent") or ""),
    }

def set_session_team_meta(session, *, run_id: str, name: str = "", agent: str = "") -> None:
    """写入/清除会话的团队身份（agent 同时作为该会话引擎的角色）。"""
    meta = getattr(session, "metadata", None)
    if not isinstance(meta, dict):
        meta = {}
        session.metadata = meta
    if run_id:
        meta["team"] = {"run_id": str(run_id), "name": str(name or ""), "agent": str(agent or "")}
        if agent:
            meta["agent"] = str(agent)
    else:
        meta.pop("team", None)
        meta.pop("agent", None)

def session_agent(session) -> str:
    """读取会话绑定的角色名（团队会话 = 成员角色；普通会话空串）。"""
    meta = getattr(session, "metadata", None)
    if isinstance(meta, dict):
        return str(meta.get("agent") or "")
    return ""

def session_is_team_member(session_or_id) -> bool:
    """会话级团队身份判定：入参可为 session 对象或 session_id。"""
    try:
        sid = session_or_id if isinstance(session_or_id, str) else str(getattr(session_or_id, "session_id", "") or "")
        if not sid:
            return False
        return TeamManager.get_instance().is_team_member(sid)
    except Exception:
        return False


# ── 成员展示标识：长会话 ID 只展示后 4 位（省 token；解析仍接受完整 ID 与短后缀）──

_MEMBER_SHORT_LEN = 4
_MEMBER_SHORT_MIN_LEN = 9  # 仅长身份 ID（session_id 32 位）缩写；历史短 ID（win_01）原样


def short_member_id(window_id: str) -> str:
    """成员标识后缀：长身份 ID（会话 ID）取后 4 位；旧短 ID 原样返回。"""
    wid = str(window_id or "")
    if len(wid) < _MEMBER_SHORT_MIN_LEN:
        return wid
    return wid[-_MEMBER_SHORT_LEN:]


def member_label(agent_name: str, window_id: str) -> str:
    """成员对外展示标识 agent@短后缀（如 plan@a453）。"""
    agent = str(agent_name or "")
    short = short_member_id(window_id)
    return f"{agent}@{short}" if short else agent


def member_ident_matches(member: dict, ident: str) -> bool:
    """成员标识匹配：角色名 / 角色@完整ID / 角色@短后缀（会话 ID 后 4 位）。"""
    ident = str(ident or "")
    if not ident:
        return False
    agent = str(member.get("agent_name") or "")
    wid = str(member.get("window_id") or "")
    if ident in (agent, wid):
        return True
    if "@" in ident:
        id_agent, id_wid = ident.rsplit("@", 1)
        if id_agent != agent or not id_wid:
            return False
        return wid == id_wid or (len(id_wid) >= 4 and wid.endswith(id_wid))
    return False


class TeamManager:
    """团队协作管理器（单例）"""

    _instance: Optional["TeamManager"] = None
    _lock = threading.Lock()

    DEFAULT_TEAM = "default"

    def __init__(self):
        self._teams_dir = self._get_teams_dir()
        self._teams_dir.mkdir(parents=True, exist_ok=True)
        self._team_cache: Dict[str, Dict[str, Any]] = {}
        self._window_counter_file = self._teams_dir / ".window_counter"
        # 活跃窗口集合。None = 主窗口尚未同步过（状态未知），此时禁止任何清理。
        # 绝不能把「未知」和「空集合」混为一谈，否则会误删全部成员邮箱。
        self._active_window_ids: Optional[set] = None
        # 保护 _team_cache / 邮箱目录的读写（check_team_member 会在 worker 线程调用）
        self._data_lock = threading.RLock()
        self.permissions = TeamPermissions(self)
        # 🛡️ T26（U3）：延迟保存挂起集合（_save_team_data(save_now=False) 标记，
        # flush_pending_saves() 批量落盘）
        self._pending_saves: set = set()
        self._mailbox_versions: dict[tuple[str, str], int] = {}
        self._task_lists: dict[tuple[str, str], dict] = {}
        self._mail_changes: dict[tuple[str, str], deque[str]] = {}
        self._init_team(self.DEFAULT_TEAM)

    # ── 单例 ─────────────────────────────────────────

    @classmethod
    def get_instance(cls) -> "TeamManager":
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls):
        cls._instance = None

    # ── 路径 ─────────────────────────────────────────

    @staticmethod
    def _get_teams_dir() -> Path:
        from ..dependencies import base_paths

        return base_paths.get_app_data_dir() / "teams"

    def _team_dir(self, team_name: str) -> Path:
        return self._teams_dir / team_name

    def _team_file(self, team_name: str) -> Path:
        return self._team_dir(team_name) / "team.json"

    def _mailboxes_dir(self, team_name: str) -> Path:
        return self._team_dir(team_name) / "mailboxes"

    def mailbox_path(self, member_id: str) -> str:
        path = self._mailbox_dir(self.DEFAULT_TEAM, member_id)
        path.mkdir(parents=True, exist_ok=True)
        return str(path)

    def _mailbox_dir(self, team_name: str, window_id: str) -> Path:
        return self._mailboxes_dir(team_name) / window_id

    # ── 持久化窗口 ID ────────────────────────────────

    def generate_window_id(self) -> str:
        with self._lock:
            try:
                if self._window_counter_file.exists():
                    counter = int(self._window_counter_file.read_text().strip())
                else:
                    counter = 1
            except (ValueError, FileNotFoundError):
                counter = 1

            window_id = f"win_{counter:02d}"
            self._window_counter_file.write_text(str(counter + 1))
            return window_id

    # ── 团队数据读写 ─────────────────────────────────

    def _init_team(self, team_name: str):
        team_dir = self._team_dir(team_name)
        team_dir.mkdir(parents=True, exist_ok=True)
        (team_dir / "mailboxes").mkdir(parents=True, exist_ok=True)

        team_file = self._team_file(team_name)
        if not team_file.exists():
            data = {
                "name": team_name,
                "created_at": time.time(),
                "members": {},
            }
            self._write_json(team_file, data)
            self._team_cache[team_name] = data
        else:
            self._team_cache[team_name] = self._read_json(team_file)
        # 尝试清理失效成员（活跃窗口集合未知时会自动跳过）
        self._cleanup_stale_members(team_name)

    # ── run_id 映射裁剪（防 templates/projects/workdirs_by_run_id 无限增长）──
    @staticmethod
    def _prune_run_mapping(mapping: Dict[str, Any], keep: set, max_entries: int = 32) -> Dict[str, Any]:
        """按插入序从旧到新淘汰非 keep 条目至 ≤max_entries，返回新 dict（原 dict 不动）。

        降级语义：条目被裁剪后，读路径按各自「未命中回退」逻辑取值
        （get_template/get_project 回退顶层字段、get_team_workdir 返回空串）——
        历史条目属于已结束的团队运行，回退行为与「从未设置」一致。
        """
        if len(mapping) <= max_entries:
            return mapping
        pruned = dict(mapping)
        for rid in list(mapping.keys()):
            if len(pruned) <= max_entries:
                break
            if rid not in keep:
                pruned.pop(rid, None)
        return pruned

    def _active_keep_set(self, data: Dict[str, Any], team_name: str, current_run_id: str) -> set:
        """三层 keep 集合：活跃成员 run_id ∪ 顶层 run_id ∪ 本次写入 run_id。

        顶层 run_id 必须保护：main_widget set_template 紧跟 start_team_run(force=True)
        调用，此刻 members 尚无新 run_id，缺这层会被当场淘汰。
        RLock 可重入，get_team_run_ids 锁内直调安全。
        """
        return (
            set(self.get_team_run_ids(team_name))
            | {data.get("run_id", "") or ""}
            | {current_run_id}
        )

    def _get_team_data(self, team_name: str) -> Dict[str, Any]:
        """读取团队数据。

        注意：此处**不做**失效成员清理。
        清理只由 set_active_window_ids() 驱动（主窗口显式同步活跃窗口时），
        避免任意读取（如 worker 线程的 check_team_member）在活跃集合
        尚未就绪时误删全部成员及其邮箱目录。
        """
        if team_name not in self._team_cache:
            self._init_team(team_name)
        return self._team_cache[team_name]

    def _save_team_data(self, team_name: str, save_now: bool = True):
        """保存团队数据。

        🛡️ T26（U3）：新增批量/延迟保存支持——save_now=False 时仅挂起
        （标记 pending，不落盘），由 flush_pending_saves() 显式批量落盘，
        供上层合并多次写盘为一次（如解散流程连续 leave_team）。默认
        save_now=True 行为与旧版完全一致（立即原子写盘），不破坏现有调用。
        """
        if team_name not in self._team_cache:
            return
        if save_now:
            self._write_json(self._team_file(team_name), self._team_cache[team_name])
        else:
            with self._data_lock:
                self._pending_saves.add(team_name)

    def flush_pending_saves(self):
        """批量落盘所有挂起的团队数据（合并多次写盘为一次）。

        🛡️ T26（U3）：与 _save_team_data(save_now=False) 配套使用。

        🛡️ W3b-R2（devil-advocate 挑刺）：写盘必须持 _data_lock——原先取
        快照后锁外读 `_team_cache[team_name]` 写盘，与 join_team 持锁内
        修改同一 dict + 锁内写盘存在竞态：flush dump 期间 join 修改 dict
        → flush 用旧/半新状态覆盖 join 的新写（状态丢失）。json.dump+
        os.replace 为毫秒级，且 join/leave 本来就持锁写盘，持锁语义一致。
        """
        with self._data_lock:
            pending = set(self._pending_saves)
            self._pending_saves.clear()
            for team_name in pending:
                if team_name in self._team_cache:
                    self._write_json(self._team_file(team_name), self._team_cache[team_name])

    @staticmethod
    def _read_json(path: Path) -> Any:
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    @staticmethod
    def _write_json(path: Path, data: Any):
        """原子写入 JSON：先写同目录临时文件，再 os.replace 原子替换。

        🛡️ F5（T4 Bug6）：原实现直接 open(path, "w") 非原子——并发读取方
        （get_mailbox_mails / get_pending_tasks 在 worker 线程调用）可能在写入
        中间读到半截/损坏的 JSON（JSONDecodeError → 空 dict → 邮件状态丢失）。
        临时文件与目标同目录保证 os.replace 原子（同文件系统）；写完立即替换，
        无 tmp 残留。
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, path)
        finally:
            # 异常路径清理临时文件，避免残留
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass

    # ── 成员清理 ─────────────────────────────────────

    def set_active_window_ids(self, window_ids: set, team_name: Optional[str] = None):
        """由主窗口同步当前真实的活跃窗口 ID 集合（跨 plugins.qt_frontend.window_registry.window_instances 收集）

        🛡️ 空集合表示活跃窗口信息不可靠（窗口 __init__ 阶段自身还未注册进
        _instances、创建/销毁时序竞态等），既不覆盖已知的有效集合，也不触发清理。
        否则会把所有成员误判为失效并 rmtree 其邮箱目录 —— 这正是
        QFileSystemWatcher 报 FindNextChangeNotification failed + 成员无法交互的根因。

        🛡️ T26（U3）：新增可选参数 team_name 限缩清理范围——
        传 None（默认，向后兼容）时遍历清理所有团队，行为与旧版完全一致；
        传 team_name 时只清理目标团队，跳过其他团队扫描（解散 A 团队时
        不再扫 B/C 团队，团队越多收益越大——根因 1 补充）。
        """
        ids = set(window_ids or ())
        if not ids:
            return
        with self._data_lock:
            self._active_window_ids = ids
            if team_name is not None:
                # 限缩：只清理目标团队，跳过其他团队扫描
                self._cleanup_stale_members(team_name)
            else:
                # 同步清理所有团队中的失效成员
                for team_name in list(self._team_cache.keys()):
                    self._cleanup_stale_members(team_name)

    def _get_active_windows(self) -> Optional[set]:
        """获取当前活跃窗口 ID 集合；无法确认时返回 None（调用方应保守跳过清理）"""
        if self._active_window_ids:
            return set(self._active_window_ids)
        # 兜底：读文件（历史上从未写入，保留兼容；文件不存在视为"未知"而非"空"，
        # 避免把所有成员误判为失效而全删邮箱目录）
        active_file = self._teams_dir / ".active_windows"
        try:
            if active_file.exists():
                data = json.loads(active_file.read_text())
                if data:
                    return set(data)
        except (json.JSONDecodeError, FileNotFoundError, OSError, TypeError):
            pass
        return None

    def _cleanup_team_members_snapshot(self, data: dict, active: set) -> bool:
        """清理顶层 team_members 快照中失效窗口记录（T18 兜底）。

        仅清理新格式记录（key=window_id，value 为含 agent_name 字段的 dict）；
        老格式记录（key=agent_name，value 无 agent_name 字段）保留——老格式
        本身按 agent_name 覆盖写不累积、且需兼容读取，不参与 window 维度清理。

        Args:
            data: 团队数据 dict（原地修改）
            active: 当前活跃窗口 ID 集合

        Returns:
            bool: 是否有变更（调用方决定是否落盘）
        """
        tm_snap = data.get("team_members") or {}
        stale_keys = [
            key for key, val in tm_snap.items() if isinstance(val, dict) and val.get("agent_name") and key not in active
        ]
        if not stale_keys:
            return False
        for key in stale_keys:
            tm_snap.pop(key, None)
        data["team_members"] = tm_snap
        return True

    def _cleanup_stale_members(self, team_name: str = DEFAULT_TEAM):
        """彻底清理失效成员：移除 member 记录 + 删除邮箱目录

        🛡️ 安全保护：活跃窗口集合为空/未知时跳过清理。
        历史 bug：窗口创建/销毁时序中 _active_window_ids 可能短暂为空集，
        导致所有成员被误判为失效，邮箱目录（含 QFileSystemWatcher 监视中的）
        被全部删除，成员无法交互。

        🛡️ T18：同步清理顶层 team_members 快照中失效窗口记录（T3 key 改为
        window_id 后只增不删 → 快照累积 → 恢复窗口数线性膨胀）。members 为
        空时也执行快照清理（解散团队后残留 wid 会在下次恢复前被清除）。
        """
        active = self._get_active_windows()
        if not active:
            # 活跃窗口信息未知（未同步 / 空集），保守跳过清理，避免误删邮箱目录
            return

        with self._data_lock:
            data = self._team_cache.get(team_name)
            if not data:
                return
            members = data.get("members", {})
            if not members:
                if self._cleanup_team_members_snapshot(data, active):
                    self._save_team_data(team_name)
                return

            stale_ids = [wid for wid in members if wid not in active]

            for wid in stale_ids:
                members.pop(wid, None)
                self._mailbox_versions.pop((team_name, wid), None)
                self._mail_changes.pop((team_name, wid), None)
                self._remove_mailbox_dir(team_name, wid)

            # 清理孤立邮箱目录：必须同时满足「无 member 记录」且「窗口不活跃」。
            # 只判 members 会误删刚 mkdir、member 记录尚未落库的活跃窗口邮箱，
            # 而该目录正被 QFileSystemWatcher 监视 → FindNextChangeNotification failed。
            mailboxes_dir = self._mailboxes_dir(team_name)
            if mailboxes_dir.exists():
                try:
                    children = list(mailboxes_dir.iterdir())
                except OSError:
                    children = []
                for child in children:
                    if child.is_dir() and child.name not in members and child.name not in active:
                        self._remove_mailbox_dir(team_name, child.name)

            if stale_ids:
                data["members"] = members
                self.permissions.invalidate_changed()
            # 🛡️ T18：失效窗口的顶层 team_members 快照同步清理（兜底——
            # 异常关闭未走 leave_team 的窗口 wid 会残留，快照累积膨胀）。
            tm_changed = self._cleanup_team_members_snapshot(data, active)
            if stale_ids or tm_changed:
                self._save_team_data(team_name)

    def _remove_mailbox_dir(self, team_name: str, window_id: str):
        """删除某个窗口的邮箱目录（容错，失败不抛异常）"""
        mailbox_dir = self._mailbox_dir(team_name, window_id)
        if mailbox_dir.exists():
            try:
                shutil.rmtree(str(mailbox_dir), ignore_errors=True)
            except Exception:
                pass

    # ── 成员管理 ─────────────────────────────────────

    def get_leader_window_id(self, team_name: str = DEFAULT_TEAM, *, run_id: Optional[str] = None) -> str:
        """按运行查找队长，兼容未指定运行的老调用。接任者仍保留原角色。"""
        with self._data_lock:
            data = self._get_team_data(team_name)
            legacy = str(data.get("leader_window_id") or "")
            if run_id is None:
                return legacy
            members = self.get_members(team_name, run_id=run_id)
            for member in members:
                if member["window_id"] == legacy:
                    return legacy
            # 另一团队创建/进入后，顶层兼容指针可能已指向别的 run。
            # 本 run 显式登记的接任队长仍然优先于角色名称。
            acting = next((m["window_id"] for m in members if m.get("acting_leader")), "")
            if acting:
                return acting
            return next((m["window_id"] for m in members if m.get("agent_name") == "leader"), "")

    def set_leader_window_id(self, window_id: str, team_name: str = DEFAULT_TEAM) -> bool:
        """登记团队 leader 窗口（create 流程：leader 是新开窗，非调用方窗口）。

        create_team 建团时不再登记 leader（调用方保持非团队成员）；leader
        窗口由主线程开窗路径 join_team 后经本方法回写顶层 leader_window_id。
        空串 = 清空（与 leave_team 的接任/清空语义一致）。
        """
        window_id = str(window_id or "")
        with self._data_lock:
            data = self._get_team_data(team_name)
            data["leader_window_id"] = window_id
            members = data.get("members", {})
            target = members.get(window_id)
            if target:
                run = target.get("run_id", "")
                # 显式登记接任者后保存 run 内唯一的 leader 投影，避免其他
                # 团队改变顶层兼容指针后，恢复的非 leader 角色再度丢失队长身份。
                for member in members.values():
                    if member.get("run_id", "") == run:
                        member.pop("acting_leader", None)
                target["acting_leader"] = True
            self.permissions.invalidate_changed()
            self._save_team_data(team_name)
        return bool(window_id)

    def create_team(
        self,
        team_label: str,
        team_role: str = "",
        agents: Optional[List[Dict[str, Any]]] = None,
        leader_window_id: str = "",
        leader_agent_name: str = "",
    ) -> Dict[str, Any]:
        """一句话建团（内聚实现，全链路 DEFAULT_TEAM 目录 + run_id 粒度）

        时序：start_team_run(force=True) 生成新 run → **槽位先写**
        templates_by_run_id[run_id]（含 runtime: True 标记，防被误当模板
        --save 回写）→ join_team 登记 leader 窗口（成员 run_id 必命中槽位，
        不落 get_template_for_run_id 的顶层回退）。

        不新建 team_name 目录：set_active_window_ids / _cleanup_stale_members
        全按 DEFAULT_TEAM 设计，团队名走 team_label 字段（join_team 已支持）。

        Args:
            team_label: 团队名（对外展示，join/快照携带）
            team_role: 团队定位描述（写槽位 description）
            agents: 成员角色清单 [{agent_name, description}]（可空，后续增补）
            leader_window_id: leader 窗口 ID（空=仅建 run+槽位，不登记 leader，
                工具层在窗口无团队身份时的降级路径）
            leader_agent_name: leader 登记用的角色名（空则取 "leader"）

        Returns:
            {"run_id", "leader_window_id", "members"}；members 为 join 后的
            成员明细（leader 未登记时空列表）
        """
        run_id = self.start_team_run(force=True)
        # 槽位先写：后续 join 的成员 run_id 必命中槽位
        self.set_template_for_run_id(
            {
                "name": team_label,
                "description": team_role,
                "agents": [a for a in (agents or []) if isinstance(a, dict) and a.get("agent_name")],
                "runtime": True,
            },
            run_id,
        )
        if leader_window_id:
            # 纯增量字段先写（崩溃窗口从「有成员无 leader=管理全拒」变为
            # 「有 leader 无成员=无害」），再 join；join 内部持同一把 RLock
            with self._data_lock:
                data = self._get_team_data(self.DEFAULT_TEAM)
                data["leader_window_id"] = leader_window_id
                self._save_team_data(self.DEFAULT_TEAM)
            self.join_team(
                window_id=leader_window_id,
                agent_name=leader_agent_name or "leader",
                run_id=run_id,
                team_label=team_label,
            )
        return {
            "run_id": run_id,
            "leader_window_id": leader_window_id,
            "members": self.get_members(run_id=run_id),
        }

    @staticmethod
    def _notify_membership_changed(window_id: str):
        from ..dependencies import base_events, event_bus

        event_bus().publish(base_events.EV_TEAM_MEMBERSHIP_CHANGED, window_id=window_id)

    def join_team(
        self,
        window_id: str,
        agent_name: str,
        team_name: str = DEFAULT_TEAM,
        run_id: str = "",
        team_label: str = "",
        model_profile: str = "",
    ):
        """窗口加入团队

        🛡️ F5（T4 Bug6）：read-modify-write 全程持 _data_lock，防止多窗口并发
        join 时成员记录互相覆盖（lost update）。_data_lock 为 RLock，内部
        _get_team_data → _init_team → _cleanup_stale_members 的重入安全。

        🛡️ F9（能力自动登记）：join 时从 AgentManager 动态解析 agent 能力，
        写入成员 capability 快照（leader 派单前零手工可见成员能力）。延迟 import
        AgentManager（agent.py:701 反向引用 team_manager，顶层 import 会循环依赖）。

        ⚠️ F3 注意：后续任务 F3（手动成员快照）会在本方法基础上叠加
        join_team 写顶层 team_members，改动点即下方 `data["members"][window_id]`
        赋值处——请保持本方法结构不变，在其上扩展。

        🛡️ M1（多团队归属）：run_id / team_label 为空时不写字段（兼容老调用），
        非空时写入 `data["members"][wid]` 与 `data["team_members"][wid]` 两处
        快照，确保 _cleanup_stale_members 清理后存活成员仍可追溯归属（top-level
        team_members 不被清理）。
        """
        with self._data_lock:
            data = self._get_team_data(team_name)
            data.setdefault("members", {})
            member = {
                "window_id": window_id,
                "agent_name": agent_name,
                "joined_at": time.time(),
            }
            # 🛡️ M1：多团队归属（仅显式传入时写入；空串保留为未归属，便于
            # 旧调用方/无 run 场景的成员继续按"本团队"规则分组）。
            if run_id:
                member["run_id"] = run_id
            if team_label:
                member["team_label"] = team_label
            if model_profile:
                member["model_profile"] = str(model_profile).strip().lower()
            # 🛡️ F9：capability 自动登记（动态解析，失败静默降级为无快照——
            # get_member_capability 会在无快照时重新动态解析，不破坏老数据）
            try:
                from ..dependencies import agents as _agents_service  # 延迟 import 防循环依赖

                am = _agents_service()
                agent = am.get_agent(agent_name) if am else None
                if agent is not None:
                    member["capability"] = self._derive_capability(agent)
            except Exception:
                pass
            data["members"][window_id] = member
            # 🛡️ F3（T2-P3 第 1 层）：顶层 team_members 快照——手动 /team --join
            # 的成员也持久化到 team.json 顶层（不被 _cleanup_stale_members 清理），
            # 恢复会话时即使成员无历史会话也能找回。
            # T3：key 从 agent_name 改为 window_id——同角色多成员（如两个 build）
            # 各占一条记录，不再互相覆盖；记录内显式存 agent_name 字段。
            data.setdefault("team_members", {})
            existing = data["team_members"].get(window_id) or {}
            snap_entry = {
                "agent_name": agent_name,
                "source": existing.get("source", "manual"),
                "joined_at": existing.get("joined_at", time.time()),
            }
            # 🛡️ M1：顶层快照同步归属字段，便于恢复路径（rebuild/join 链）回填。
            if run_id:
                snap_entry["run_id"] = run_id
            if team_label:
                snap_entry["team_label"] = team_label
            if model_profile:
                snap_entry["model_profile"] = str(model_profile).strip().lower()
            data["team_members"][window_id] = snap_entry
            self.permissions.invalidate_changed()
            self._save_team_data(team_name)
        self._mailbox_dir(team_name, window_id).mkdir(parents=True, exist_ok=True)
        self._notify_membership_changed(window_id)

    def leave_team(self, window_id: str, team_name: str = DEFAULT_TEAM, save_now: bool = True):
        """窗口离开团队（同时清理邮箱目录）

        🛡️ F5（T4 Bug6）：成员移除 + 落盘持 _data_lock，防止与并发 join /
        _cleanup_stale_members 互相覆盖；邮箱目录 rmtree 放锁外（幂等容错）。

        🛡️ T26（U3）：邮箱目录 rmtree 改为后台线程执行——团队运行越久
        邮件越多，Windows 上逐文件删除 + 杀软扫描可耗时数百毫秒~秒级，
        原同步删除会阻塞 UI 主线程（解散团队卡顿根因 3）。rmtree 幂等
        （ignore_errors=True）、下次 join 前 mkdir(parents=True, exist_ok=True)
        幂等，后台删除安全；内存态成员清理照旧即时完成。

        🛡️ W3b-1（W2 联调审查问题 2 + devil-advocate U3-Y1）：新增 save_now
        透传——批量解散场景（循环调用 leave_team）可传 save_now=False 挂起
        落盘，循环结束后统一 flush_pending_saves() 合并为一次写盘（n 次
        json.dump+os.replace → 1 次）。默认 True 保持向后兼容，所有现有
        调用点行为完全不变（立即写盘）。save_now=False 时：
        - 内存态成员/快照清理照旧即时完成（延迟的只是落盘）
        - 落盘挂起到 _pending_saves（U3 机制），由 flush_pending_saves() 批量落盘
        - 中途异常也不丢团队状态：内存态已更新（下次 flush/join 前的
          _get_team_data 读到最新）；flush 时以 _team_cache 为准全量写盘
          （写的是最新内存态，而非各次 leave 的中间态）
        ⚠️ 契约：save_now=False 的调用方**必须随后调用 flush_pending_saves()**，
        否则该团队的解散/成员变更不会落盘（崩溃丢状态）。
        """
        with self._data_lock:
            data = self._get_team_data(team_name)
            data.setdefault("members", {})
            if window_id in data["members"]:
                _leaving_run = (data["members"].get(window_id) or {}).get("run_id", "")
                was_leader = self.get_leader_window_id(team_name, run_id=_leaving_run) == window_id
                data["members"].pop(window_id, None)
                self._mailbox_versions.pop((team_name, window_id), None)
                self._mail_changes.pop((team_name, window_id), None)
                # 该 run 已无成员 → 淘汰任务清单缓存，防 _task_lists 无界增长
                if _leaving_run and not any(
                    isinstance(m, dict) and m.get("run_id", "") == _leaving_run
                    for m in data["members"].values()
                ):
                    self._task_lists.pop((team_name, _leaving_run), None)
                # 🛡️ T18：同步清理该窗口的顶层 team_members 快照记录。
                # T3 将快照 key 改为 window_id 后只增不删（leave/_cleanup 只清
                # members）→ 恢复路径每次 join 新窗口 wid 累积旧记录 → 快照
                # 计数膨胀 → 恢复窗口数随恢复次数线性膨胀（2→4→6…）。
                # leave 即该窗口退出团队，快照记录同步删除，恢复窗口数收敛。
                tm_snap = data.get("team_members") or {}
                if window_id in tm_snap:
                    tm_snap.pop(window_id, None)
                    data["team_members"] = tm_snap
                if was_leader:
                    survivors = self.get_members(team_name, run_id=_leaving_run)
                    successor = min(
                        survivors,
                        key=lambda m: (m.get("agent_name") != "leader", m.get("joined_at", 0)),
                        default=None,
                    )
                    if successor:
                        successor["acting_leader"] = True
                    if data.get("leader_window_id") == window_id:
                        # 仅剩一个其他团队时，旧接口也应指向该队自己的队长。
                        other_runs = {m.get("run_id", "") for m in data["members"].values()}
                        data["leader_window_id"] = successor["window_id"] if successor else ""
                        if not successor and len(other_runs) == 1:
                            data["leader_window_id"] = self.get_leader_window_id(team_name, run_id=other_runs.pop())
                        if not data["members"]:
                            # 只清该 run 的快照：多团队并存时其他团队（已落盘未恢复）的记录仍需保留
                            tm_snap = data.get("team_members") or {}
                            if _leaving_run:
                                data["team_members"] = {
                                    k: v
                                    for k, v in tm_snap.items()
                                    if not (isinstance(v, dict) and str(v.get("run_id") or "") == _leaving_run)
                                }
                            else:
                                data["team_members"] = {}
                self.permissions.invalidate_changed()
                self._save_team_data(team_name, save_now=save_now)

        # 清理邮箱目录（后台线程，主线程不再同步阻塞在磁盘删除上）
        mailbox_dir = self._mailbox_dir(team_name, window_id)
        if mailbox_dir.exists():
            self._rmtree_async(mailbox_dir)
        self._notify_membership_changed(window_id)

    def remove_member(
        self,
        window_id: Optional[str] = None,
        agent_name: Optional[str] = None,
        team_name: str = DEFAULT_TEAM,
        *,
        run_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """按 window_id / agent_name 移除成员（纯数据层，不做权限校验）

        - 两参至少给一个；window_id 优先（精确移除单个成员）
        - 按 agent_name 移除**全部**同名成员（多同名不遗漏）
        - 复用 leave_team：members/team_members 清理 + 邮箱目录后台删除 +
          leader 接任逻辑

        Returns:
            移除明细列表 [{window_id, agent_name}]；无匹配返回空列表
        """
        if not window_id and not agent_name:
            logger.warning("[TeamManager.remove_member] window_id / agent_name 至少给一个")
            return []
        removed: List[Dict[str, Any]] = []
        with self._data_lock:
            for member in self.get_members(team_name, run_id=run_id):
                wid = member["window_id"]
                if (window_id and wid != window_id) or (not window_id and member["agent_name"] != agent_name):
                    continue
                self.leave_team(wid, team_name=team_name)
                removed.append({"window_id": wid, "agent_name": member["agent_name"]})
        return removed

    @staticmethod
    def _rmtree_async(path: Path):
        """后台线程删除目录树（幂等容错），不阻塞调用线程。

        🛡️ T26（U3）：leave_team 的邮箱目录删除从主线程移到后台——
        rmtree 是纯磁盘操作，与内存态/_data_lock 无共享状态，放后台
        线程安全；leave 时 watcher 已停，目录删除不会触发重建。

        🛡️ F3（devil-advocate D1 U3-R1）：消除"leave 后快速 rejoin 同目录"
        竞态。时序：leave_team → 本方法启动后台 rmtree → 用户立即重新加入
        同一团队（window_id 复用）→ join 的 mkdir 建新目录 → 若 rmtree 直接
        删原路径，后到的删除会误删新目录，邮箱功能失效。
        修复：**先把原目录原子改名为唯一临时名**（同父目录 rename 原子且
        快，主线程仅此一步、不阻塞），后台线程只删临时目录——join 的
        mkdir 在原路径创建全新目录，与后台删除的临时名互不干扰，竞态消除。
        正常路径（leave 后不立即重进）零额外开销；rename 失败（目录被并发
        删除/权限）时回退直接删原路径（幂等容错，ignore_errors=True）。
        """
        parent = path.parent
        tmp_path = parent / f".{path.name}.rmtree.{os.getpid()}.{uuid.uuid4().hex[:8]}"
        try:
            path.rename(tmp_path)  # 原子改名：原路径立即释放，后续 mkdir 安全
        except OSError:
            # rename 失败（目录可能已被并发删除）：回退直接删原路径（幂等）
            tmp_path = path
        target = str(tmp_path)

        def _do_rmtree():
            try:
                shutil.rmtree(target, ignore_errors=True)
            except Exception:
                pass

        threading.Thread(target=_do_rmtree, daemon=True, name=f"team-rmtree-{path.name}").start()

    def get_members(
        self,
        team_name: str = DEFAULT_TEAM,
        run_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """获取团队成员列表。

        🛡️ M1（多团队归属过滤）：
        - run_id=None  → 返回全部成员（向后兼容）
        - run_id=""    → 仅返回无归属成员（m.get("run_id","")==""）
        - run_id="x"  → 仅返回归属该 run 的成员

        过滤在内存中按成员 dict 的 run_id 字段判定，不依赖持久化键。
        """
        members = list(self._get_team_data(team_name).get("members", {}).values())
        if run_id is None:
            return members
        if run_id == "":
            return [m for m in members if not m.get("run_id")]
        return [m for m in members if m.get("run_id") == run_id]

    def get_member_run_id(
        self,
        window_id: str,
        team_name: str = DEFAULT_TEAM,
    ) -> str:
        """🛡️ M1：反查成员所属 run_id（多团队拦截关键 API）。

        非成员 / 老成员（无 run_id 字段）均返回空串。优先取顶层
        `team_members` 快照（_cleanup_stale_members 不清理），其次回退
        到 `members`，保证恢复路径与活跃成员两种视角一致。
        """
        with self._data_lock:
            data = self._get_team_data(team_name)
            snap = (data.get("team_members") or {}).get(window_id)
            if isinstance(snap, dict) and snap.get("run_id"):
                return snap["run_id"]
            member = (data.get("members") or {}).get(window_id)
            if isinstance(member, dict) and member.get("run_id"):
                return member["run_id"]
        return ""

    def get_member_agent_name(
        self,
        window_id: str,
        team_name: str = DEFAULT_TEAM,
    ) -> str:
        """按窗口 ID 取该成员分领的角色名（agent_name）。

        与 get_member_run_id 同口径：优先取顶层 `team_members` 快照
        （_cleanup_stale_members 不清理），其次回退活跃 `members`。
        非成员返回空串。
        """
        if not window_id:
            return ""
        with self._data_lock:
            data = self._get_team_data(team_name)
            snap = (data.get("team_members") or {}).get(window_id)
            if isinstance(snap, dict) and snap.get("agent_name"):
                return str(snap["agent_name"])
            member = (data.get("members") or {}).get(window_id)
            if isinstance(member, dict) and member.get("agent_name"):
                return str(member["agent_name"])
        return ""

    def get_member_by_agent(self, agent_name: str, team_name: str = DEFAULT_TEAM) -> Optional[Dict[str, Any]]:
        """通过智能体名查找成员（唯一匹配时返回；多个匹配返回第一个活跃的）"""
        members = self.get_members(team_name)
        matches = [m for m in members if m.get("agent_name") == agent_name]
        if not matches:
            return None
        # 多个同名时，返回第一个
        return matches[0]

    def find_member(
        self, identifier: str, team_name: str = DEFAULT_TEAM, *, run_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """通过标识符查找成员。

        支持格式：
        - agent_name：按 agent 名查找（单匹配直接返回，多匹配返回第一个）
        - agent_name@window_id：精确匹配某个窗口的成员
        """
        if "@" in identifier:
            members = self.get_members(team_name)
            # 精确匹配：agent@window_id
            parts = identifier.rsplit("@", 1)
            agent = parts[0]
            wid = parts[1]
            for m in members:
                if m.get("agent_name") == agent and m.get("window_id") == wid:
                    return m
            # 短后缀匹配（展示层用 session_id 后 4 位）：仅唯一命中才有效
            if wid and len(wid) >= 4:
                suffix = [
                    m
                    for m in members
                    if m.get("agent_name") == agent
                    and str(m.get("window_id") or "").endswith(wid)
                ]
                if len(suffix) == 1:
                    return suffix[0]
            return None

        # 按 agent 名匹配
        return next((m for m in self.get_members(team_name, run_id=run_id) if m.get("agent_name") == identifier), None)

    def is_team_member(self, window_id: str, team_name: str = DEFAULT_TEAM) -> bool:
        data = self._get_team_data(team_name)
        return window_id in data.get("members", {})

    # ── 成员能力（F9：能力自动登记 + 派单前可见）──────────

    # task_tags 关键词推导规则（复用 team.md 权限推导关键词表）：
    # 编码/实现/builder→implement；规划/plan/只读→plan；审查/review/审计→review；
    # 诊断/debug/修复→diagnose；探索/explore→explore；统筹/leader→lead；
    # 默认按 can_write 兜底（可写→implement，否则按 role_desc）。
    _CAPABILITY_TAG_KEYWORDS = {
        "implement": ("编码", "实现", "builder", "开发", "写代码", "implement", "落地", "构建"),
        "plan": ("规划", "方案", "计划", "蓝图", "plan", "只读", "分析路径", "建模"),
        "review": ("审查", "审计", "review", "评审", "质检", "检查", "reviewer", "audit"),
        "diagnose": ("诊断", "debug", "修复", "复现", "定位根因", "bug", "回归"),
        "explore": ("探索", "explore", "理解代码", "调研", "调查", "扫描", "梳理"),
        "lead": ("统筹", "leader", "协调", "分发", "汇总", "监控进度", "lead"),
    }

    @staticmethod
    def _derive_capability(agent) -> Dict[str, Any]:
        """从 Agent 对象推导能力摘要（join 快照 + 动态解析共用）。

        Args:
            agent: plugins.session_backend.core.conversation.agent.Agent 实例（name/description/mode/permission/tools）

        Returns:
            {
                "agent_name", "role_desc"(Agent.description), "mode",
                "permissions"(原始 permission dict),
                "can_write"(write/edit/multi_edit 是否 allow),
                "can_bash", "can_team"(团队工具能力，团队成员恒 True——T16),
                "task_tags"(关键词推导的标签列表)
            }
        """
        name = str(getattr(agent, "name", "") or "")
        desc = str(getattr(agent, "description", "") or "")
        mode = getattr(agent, "mode", None)
        permission = dict(getattr(agent, "permission", None) or {})
        tools = dict(getattr(agent, "tools", None) or {})

        def _is_allowed(tool: str) -> bool:
            """判定工具是否 allow：agent.tools（白名单 dict）优先，permission 其次。"""
            tool_lower = tool.lower()
            if tools:
                # tools 白名单语义：tools 非空时未列出的工具全部拒绝
                return bool(tools.get(tool_lower, False))
            val = permission.get(tool_lower)
            if val is None:
                val = permission.get("*", "allow")
            return str(val).lower() == "allow"

        def _group_tools(group_name: str) -> list:
            """按注册表分组取工具名（能力判定不写死工具名，随插件 group 声明）"""
            try:
                from ..toolkit import _ensure_plugin_tools_loaded
                from ..toolkit.registry import ToolRegistry

                _ensure_plugin_tools_loaded()
                return list(ToolRegistry.get_instance().tools_in_group(group_name))
            except Exception:
                return []

        # can_write：注册表"文件写入"分组的工具（write/edit/multi_edit）全部 allow
        write_tools = _group_tools("文件写入")
        can_write = all(_is_allowed(t) for t in write_tools) if write_tools else False
        # can_bash：单工具能力判定（bash 即能力名，非写死集合）
        can_bash = _is_allowed("bash")
        # 🛡️ T16：can_team 对团队成员恒真——团队工具（team_send_message /
        # team_manage(action=list)）的实际可用性由 schema 层按 is_in_team 判定
        # （agent.py get_agent_tools_schema：仅团队成员可见），与 agent 静态
        # permission/tools 白名单无关。review 等只读角色 permission 不含
        # team_* 条目 → 旧逻辑按静态权限判定得 False，误显示"团队✗"。
        # 本函数仅在团队成员上下文调用（join 快照 / get_member_capability
        # 动态解析），团队成员必然可用团队工具 → 恒 True。
        can_team = True

        # task_tags：按关键词表匹配（name + description 全文），无匹配时按 can_write 兜底
        text = f"{name} {desc}".lower()
        tags: List[str] = []
        for tag, keywords in TeamManager._CAPABILITY_TAG_KEYWORDS.items():
            if any(k.lower() in text for k in keywords):
                tags.append(tag)
        if not tags:
            tags.append("implement" if can_write else "plan")

        return {
            "agent_name": name,
            "role_desc": desc,
            "mode": mode,
            "permissions": permission,
            "can_write": can_write,
            "can_bash": can_bash,
            "can_team": can_team,
            "task_tags": tags,
        }

    def get_member_capability(self, agent_name: str, team_name: str = DEFAULT_TEAM) -> Optional[Dict[str, Any]]:
        """获取成员能力：动态解析优先（读 AgentManager），join 快照兜底。

        🛡️ F9：老 team.json members 无 capability 字段 / agent 文件被删除时，
        用 .get() 兜底动态解析，不破坏老数据；动态解析失败返回 None（调用方
        显示"未知"）。
        """
        if not agent_name:
            return None
        # 1. 动态解析优先（agent 文件存在时能力最新）
        try:
            from ..dependencies import agents as _agents_service  # 延迟 import 防循环依赖

            am = _agents_service()
            agent = am.get_agent(agent_name) if am else None
            if agent is not None:
                return self._derive_capability(agent)
        except Exception:
            pass
        # 2. join 快照兜底（agent 文件删除 / 动态解析异常时用登记时的快照）
        with self._data_lock:
            data = self._get_team_data(team_name)
            for member in (data.get("members") or {}).values():
                if member.get("agent_name") == agent_name and member.get("capability"):
                    return dict(member["capability"])
        return None

    def match_members(self, task_type: str, team_name: str = DEFAULT_TEAM) -> List[Dict[str, Any]]:
        """按任务类型匹配成员：返回 task_tags 含该类型的成员列表（含 capability）。

        供 leader 派单前筛选可用成员。task_type 如 "implement"/"plan"/"review"/
        "diagnose"/"explore"/"lead"。无匹配返回空列表。
        """
        results: List[Dict[str, Any]] = []
        with self._data_lock:
            data = self._get_team_data(team_name)
            for member in (data.get("members") or {}).values():
                cap = member.get("capability") or {}
                tags = cap.get("task_tags") or []
                if task_type in tags:
                    results.append(dict(member))
        return results

    def rebuild_team_members_snapshot(
        self,
        entries: List[Tuple[str, ...]],
        team_name: str = DEFAULT_TEAM,
        *,
        run_id: str = "",
    ):
        """重建顶层 team_members 快照（T18：恢复路径专用，窗口数防膨胀）。

        恢复窗口每次都是全新 window_id，join 只增不删会累积历史 wid →
        快照计数膨胀 → 下次恢复窗口数随恢复次数线性膨胀（2→4→6…）。
        重建 = 清空旧记录，仅保留本次实际恢复的 (window_id, agent_name)，
        多次恢复窗口数恒定（= 成员数）。

        保持 T3 语义：同角色多成员（异 wid）各保留一条；模板 agents 不在
        team_members 中（get_team_member_snapshot 并集时模板优先）。

        🛡️ M1：entries 中单项支持 2 元组 (wid, agent) 或 4 元组
        (wid, agent, run_id, team_label)——后者把多团队归属一并写入快照，
        用于恢复路径直接把窗口绑回原 run。

        run_id 非空时只替换该 run 的快照记录，保留其它团队的条目
        （旧实现整表覆盖，多团队并存下会把别的团队快照清空 →
        其它团队成员会话后续保存把 DB team_members 覆盖成空）。

        Args:
            entries: [(window_id, agent_name), ...] 或
                [(window_id, agent_name, run_id, team_label), ...]
            run_id: 仅替换该 run 的记录（空串=整表重建，兼容旧调用）
        """
        with self._data_lock:
            data = self._get_team_data(team_name)
            if run_id:
                snapshot = {
                    key: dict(value)
                    for key, value in (data.get("team_members") or {}).items()
                    if not (isinstance(value, dict) and str(value.get("run_id") or "") == run_id)
                }
            else:
                snapshot = {}
            for entry in entries:
                # 🛡️ M1：兼容 2 元组（wid, agent）与 4 元组（wid, agent, run_id, team_label）
                wid = str(entry[0] or "").strip() if len(entry) >= 1 else ""
                agent = str(entry[1] or "").strip() if len(entry) >= 2 else ""
                entry_run_id = str(entry[2]).strip() if len(entry) >= 3 and entry[2] is not None else ""
                team_label = str(entry[3]).strip() if len(entry) >= 4 and entry[3] is not None else ""
                model_profile = str(entry[4]).strip() if len(entry) >= 5 and entry[4] is not None else ""
                if wid and agent:
                    rec = {
                        "agent_name": agent,
                        "source": "restore",
                        "joined_at": time.time(),
                    }
                    if entry_run_id:
                        rec["run_id"] = entry_run_id
                    if team_label:
                        rec["team_label"] = team_label
                    if model_profile:
                        rec["model_profile"] = model_profile
                    snapshot[wid] = rec
            data["team_members"] = snapshot
            self._save_team_data(team_name)

    def get_team_member_snapshot(self, team_name: str = DEFAULT_TEAM, run_id: str = "") -> List[Dict[str, Any]]:
        """获取团队成员快照（去重有序）：模板 agents ∪ 手动 join 快照 team_members。

        🛡️ F3（T2-P3 第 1 层）：手动 /team --join 的成员记录在 team.json 顶层
        team_members 键（不受 _cleanup_stale_members 清理、不依赖当前活跃窗口），
        恢复会话时用本方法找回"无会话记录但确实加入过"的成员。

        🛡️ M1-r（run 过滤）：传入 run_id 时只返回该团队运行（run）的成员——
        M1 多团队并存时多个 run 的成员同存于 default team.json 的 team_members，
        不过滤会把其他团队的成员混入会话快照（会话保存"成员污染"根因）。
        模板 agents 无 run 归属（模板是全局的，可能已被其他团队覆盖），
        指定 run_id 时**不包含**模板 agents——模板加载路径所有角色都会
        join_team 写入 team_members（带 run_id），该 run 的模板角色必然在
        快照记录中；模板 agents 兜底仅用于不指定 run 的旧语义（F3 找回）。

        🛡️ M1-r'（多团队并存严格匹配）：run_id 非空时**严格匹配** rec_run，
        空 rec_run（无归属字段，常见于 M1 前老数据 / 其他路径未传 run_id 的
        join_team）不再兜底——多团队并存下若不过滤会把"无主"成员算入所有
        run 的快照，污染合并条目的成员列表（"多了其他团队的成员"bug 根因）。
        老成员找回路径改走 `rebuild_team_members_snapshot` 或 `get_members()`，
        不再依赖本方法的"无主兜底"。

        T3：返回成员记录列表（含 window_id），支持同角色多成员（两个 build
        各占一条记录）。team_members 兼容双形态 key：
        - 新格式：key = window_id，value 含 agent_name 字段
        - 老格式：key = agent_name，value 无 agent_name 字段（T3 前落库数据）

        Args:
            run_id: 可选。指定时仅返回该 run 的成员（rec_run 必须严格匹配；
                空串时不过滤，兼容旧语义——单团队时代"无 run_id 即本团队"）。

        Returns:
            成员记录列表 [{"agent_name": ..., "window_id": ...}]（模板 agents 在前，
            手动快照补充，按 (agent_name, window_id) 去重）
        """
        with self._data_lock:
            data = self._get_team_data(team_name)
            records: List[Dict[str, Any]] = []
            seen: set = set()

            def _add(agent_name: str, window_id: str = "", model_profile: str = ""):
                agent_name = str(agent_name or "").strip()
                window_id = str(window_id or "").strip()
                key = (agent_name, window_id)
                if agent_name and key not in seen:
                    seen.add(key)
                    records.append({"agent_name": agent_name, "window_id": window_id, "model_profile": model_profile})

            # 1. 模板 agents（模板定义的角色优先，无 window_id）。
            #    仅不指定 run_id 时包含（模板无 run 归属，多团队并存时可能
            #    是其他团队覆盖后的模板——指定 run 时混入会污染本 run 快照）。
            if not run_id:
                template = data.get("template") or {}
                for item in template.get("agents") or []:
                    if isinstance(item, dict) and item.get("agent_name"):
                        _add(item["agent_name"])
            # 2. 手动 join 快照（补充模板之外的成员；兼容新老 key 形态）
            for key, value in (data.get("team_members") or {}).items():
                # 🛡️ M1-r'：run_id 非空时严格匹配 rec_run——
                # 空 rec_run（无主成员）不算入任何 run 的快照，避免污染合并条目。
                rec_run = ""
                if isinstance(value, dict):
                    rec_run = str(value.get("run_id") or "").strip()
                if run_id:
                    if rec_run != run_id:
                        continue
                # rec_run == run_id（或 run_id 为空）时保留
                if isinstance(value, dict) and value.get("agent_name"):
                    # 新格式：key = window_id，value 含 agent_name
                    _add(value["agent_name"], key, str(value.get("model_profile") or ""))
                else:
                    # 老格式：key = agent_name，value 无 agent_name 字段
                    _add(key)
            return records

    # ── 团队模板上下文 ────────────────────────────────

    def set_template(self, template_info: dict, team_name: str = DEFAULT_TEAM):
        """设置当前团队的模板上下文（/team --load=<name> 加载模板时写入）

        Args:
            template_info: {"name": ..., "description": ..., "agents": [...]}
                agents 每项为 {"agent_name": ..., "description": ...}（角色描述可为空，
                兼容旧模板 / 手动加入成员）
                供 SessionStart hook 注入团队描述 + 各成员角色描述
        """
        data = self._get_team_data(team_name)
        data["template"] = template_info
        self._save_team_data(team_name)

    def get_template(self, team_name: str = DEFAULT_TEAM) -> Optional[Dict[str, Any]]:
        """获取当前团队的模板上下文（无模板时返回 None）

        .. deprecated::
            多团队并存下此接口读取顶层 ``template`` 单槽，多 run_id 会互相
            覆盖。请改用 :meth:`get_template_for_run_id` 传当前 run_id 读
            专属槽；本接口保留仅为兼容老调用方。
        """
        data = self._get_team_data(team_name)
        return data.get("template")

    def set_template_for_run_id(
        self,
        template_info: dict,
        run_id: str,
        team_name: str = DEFAULT_TEAM,
    ):
        """按 run_id 粒度设置模板上下文（写入 team.json **顶层**
        ``templates_by_run_id[run_id]``，与 ``projects_by_run_id`` 平级）。

        设计动机：tab_panel 团队框以 run_id 分组，而旧 set_template 以
        team_name（默认 DEFAULT_TEAM）粒度存储——同模板多次加载产生多个
        run_id 时所有团队共享 DEFAULT_TEAM.template，导致多团队并存时
        ``/team --load=A 后建团队 → /team --load=B 后建团队 → A 的成员窗口
        _team_name 全部变成 B 的模板名`` 的 bug。

        本接口以 run_id 粒度存储，与 tab_panel 分组维度对齐；旧 set_template
        保留（team_name 粒度）仅为兼容老调用方。

        Args:
            template_info: {"name": ..., "description": ..., "agents": [...]}
                agents 每项为 {"agent_name": ..., "description": ...}
            run_id: 团队运行标识（uuid hex，空串时静默 no-op）
            team_name: 团队名（仅用于定位 team.json 路径，默认 DEFAULT_TEAM）
        """
        if not run_id:
            return
        with self._data_lock:
            data = self._get_team_data(team_name)
            mapping = data.get("templates_by_run_id") or {}
            if mapping.get(run_id) == template_info:
                return
            # 复制 + 写回，避免多线程下直接改 dict 引发的并发问题
            new_mapping = dict(mapping)
            new_mapping[run_id] = template_info
            # 先加后裁：keep 含本次写入项不会被淘汰，稳态 ≤32
            new_mapping = self._prune_run_mapping(new_mapping, self._active_keep_set(data, team_name, run_id))
            data["templates_by_run_id"] = new_mapping
            self._save_team_data(team_name)

    def get_template_for_run_id(
        self,
        run_id: str,
        team_name: str = DEFAULT_TEAM,
    ) -> Optional[Dict[str, Any]]:
        """按 run_id 粒度读取模板上下文（未设置时回退顶层 ``template`` 字段）

        回退策略：``templates_by_run_id`` 不存在该 run_id 时返回顶层 ``template``
        字段值（兼容仅用旧 set_template 写入的老团队）。读不到任何值时返回
        None（与旧 get_template 行为一致）。

        Args:
            run_id: 团队运行标识（uuid hex）
            team_name: 团队名（默认 DEFAULT_TEAM）
        """
        with self._data_lock:
            data = self._get_team_data(team_name)
            mapping = data.get("templates_by_run_id") or {}
            if run_id and run_id in mapping:
                return mapping[run_id]
            # 回退：未注册 run_id 或老数据无 templates_by_run_id 时返回顶层 template
            return data.get("template")

    # ── 团队标签（M1 多团队并存：人名/label）──

    def get_team_label(self, team_name: str = DEFAULT_TEAM) -> str:
        """🛡️ M1：当前团队对外展示的标签。

        优先级：模板 `template["name"]` > 团队目录名 > `"default"`。
        模板加载（/team --load）后会写入 template.name，作为用户在
        `team_manage(action=list)` 等场景看到的"团队名"。
        """
        data = self._get_team_data(team_name)
        template = data.get("template") or {}
        name = template.get("name") if isinstance(template, dict) else None
        if name:
            return str(name)
        return team_name or "default"

    def get_team_label_by_run(
        self,
        run_id: str,
        team_name: str = DEFAULT_TEAM,
    ) -> str:
        """🛡️ M1：按 run_id 反查对应的 team_label。

        跨团队沟通提示中需要展示"目标团队 X"——扫描 team_members 快照
        找到 run_id 命中任一记录的 team_label；无则回退 run_id 本身
        （仍可识别但不友好）。
        """
        if not run_id:
            return ""
        with self._data_lock:
            data = self._get_team_data(team_name)
            for records in ("members", "team_members"):
                for entry in (data.get(records) or {}).values():
                    if isinstance(entry, dict) and entry.get("run_id") == run_id:
                        label = str(entry.get("team_label") or "").strip()
                        if label and label != run_id:
                            return label
            template = (data.get("templates_by_run_id") or {}).get(run_id) or {}
            if template.get("name"):
                return template["name"]
        return run_id

    def update_member_team(
        self,
        window_id: str,
        run_id: str = "",
        team_label: str = "",
        team_name: str = DEFAULT_TEAM,
    ) -> bool:
        """🛡️ M1：补写成员的 run_id / team_label（恢复路径专用）。

        用于历史会话恢复时把 run 归属回填到老成员记录——
        非成员静默跳过（返回 False）；至少一个非空字段才落盘，避免
        无意义写盘；同步更新顶层 `team_members` 快照。
        """
        wid = str(window_id or "").strip()
        if not wid:
            return False
        with self._data_lock:
            data = self._get_team_data(team_name)
            members = data.setdefault("members", {})
            if wid not in members:
                return False
            if not run_id and not team_label:
                return False
            member = members[wid]
            if run_id:
                member["run_id"] = run_id
            if team_label:
                member["team_label"] = team_label
            # 顶层快照同步
            tm_snap = data.setdefault("team_members", {})
            snap = tm_snap.get(wid)
            if isinstance(snap, dict):
                if run_id:
                    snap["run_id"] = run_id
                if team_label:
                    snap["team_label"] = team_label
                tm_snap[wid] = snap
            self._save_team_data(team_name)
        self._notify_membership_changed(wid)
        return True

    # ── 团队运行标识（run_id，方案 A 团队会话恢复）──

    def start_team_run(self, team_name: str = DEFAULT_TEAM, force: bool = False) -> str:
        """开始一次团队运行：生成并持久化 run_id（幂等）

        方案 A 团队会话恢复：每次 /team --load 开始一次团队运行时，
        生成 uuid4 写入 team.json **顶层**（与 members 平级）——
        而非成员级字段。这样 _cleanup_stale_members 清理失效成员时
        只动 members，不会丢失 run_id，同一团队的所有成员共享同一 run_id。

        幂等语义：团队已存在 run_id 时直接复用（避免 /team --load 重复
        触发时刷新运行标识，导致历史会话与当前运行脱钩）；无 run_id 时
        生成新值并落盘。

        Args:
            force: True 时无条件生成新 run_id 并落盘（用于"一键恢复"——
                恢复是一次新的团队运行，必须与历史 run_id 区分，
                否则恢复出的新会话仍归属旧 run_id，导致历史面板
                分组/恢复再次串台）。

        Returns:
            run_id（uuid4 hex 字符串）
        """
        with self._data_lock:
            data = self._get_team_data(team_name)
            run_id = data.get("run_id")
            if force or not run_id:
                run_id = uuid.uuid4().hex
                data["run_id"] = run_id
                self._save_team_data(team_name)
            return run_id

    def advance_run(self, previous: str, window_ids: list[str]) -> str:
        """新一轮原子更新成员、恢复快照及本队配置，旧任务与回执保留在原运行。"""
        name = self.DEFAULT_TEAM
        with self._data_lock:
            data = self._get_team_data(name)
            members = data.get("members", {})
            if not window_ids or any(
                wid not in members or members[wid].get("run_id", "") != previous for wid in window_ids
            ):
                return ""
            rid = uuid.uuid4().hex
            data["run_id"] = rid
            for wid in window_ids:
                members[wid]["run_id"] = rid
                snapshot = data.get("team_members", {}).get(wid)
                if snapshot:
                    snapshot["run_id"] = rid
            keep = self._active_keep_set(data, name, rid)
            for key in ("templates_by_run_id", "projects_by_run_id", "workdirs_by_run_id", "origins_by_run_id"):
                mapping = data.get(key) or {}
                if previous not in mapping:
                    continue
                value = mapping[previous]
                if key == "origins_by_run_id":
                    value = {"session": value["session"], "label": value["label"]}
                mapping[rid] = value
                data[key] = self._prune_run_mapping(mapping, keep)
            if previous not in keep:
                self._task_lists.pop((name, previous), None)
            self._save_team_data(name)
        for wid in window_ids:
            self._notify_membership_changed(wid)
        return rid

    def get_team_run_id(self, team_name: str = DEFAULT_TEAM) -> str:
        """获取当前团队的 run_id（未开始团队运行 / 老团队无 run_id 时返回空串）"""
        with self._data_lock:
            data = self._get_team_data(team_name)
            return data.get("run_id", "") or ""

    def get_team_title_for_run_id(self, run_id: str, team_name: str = DEFAULT_TEAM) -> str:
        """读取团队运行级共享标题。空值表示该 run 尚无任务标题。"""
        if not run_id:
            return ""
        with self._data_lock:
            data = self._get_team_data(team_name)
            titles = data.get("titles_by_run_id") or {}
            return str(titles.get(run_id) or "").strip()

    def set_team_title_for_run_id(
        self,
        title: str,
        run_id: str,
        team_name: str = DEFAULT_TEAM,
        *,
        overwrite: bool = False,
    ) -> bool:
        """保存团队运行级共享标题。

        首次生成采用首次写入语义，避免成员切到新会话时覆盖团队标题。
        用户显式重命名时可传 overwrite=True。标题跟随 run_id 隔离，
        新团队运行不会继承上一轮任务名。
        """
        if not run_id:
            return False
        clean = " ".join(str(title or "").split())
        if not clean:
            return False
        with self._data_lock:
            data = self._get_team_data(team_name)
            titles = dict(data.get("titles_by_run_id") or {})
            current = str(titles.get(run_id) or "").strip()
            if current == clean or (current and not overwrite):
                return False
            titles[run_id] = clean
            keep = self._active_keep_set(data, team_name, run_id)
            data["titles_by_run_id"] = self._prune_run_mapping(titles, keep)
            self._save_team_data(team_name)
            return True

    def get_team_run_ids(self, team_name: str = DEFAULT_TEAM) -> List[str]:
        """🛡️ M1：列出当前团队中所有出现过的 run_id（去重，按首次出现顺序）。

        来源：顶层 `team_members` 快照 ∪ 活跃 `members`——前者覆盖 _cleanup
        后仍存活的恢复成员，后者覆盖尚未触发 _cleanup 的活跃窗口。
        无归属成员（run_id 为空）不计入。多团队并存判断（>1）由调用方进行。
        """
        seen: List[str] = []
        seen_set = set()
        with self._data_lock:
            data = self._get_team_data(team_name)
            for entry in (data.get("team_members") or {}).values():
                rid = entry.get("run_id") if isinstance(entry, dict) else None
                if rid and rid not in seen_set:
                    seen_set.add(rid)
                    seen.append(rid)
            for member in (data.get("members") or {}).values():
                rid = member.get("run_id") if isinstance(member, dict) else None
                if rid and rid not in seen_set:
                    seen_set.add(rid)
                    seen.append(rid)
        return seen

    def resolve_run_id_for_project(
        self,
        project: str,
        workdir: str = "",
        team_name: str = DEFAULT_TEAM,
    ) -> str:
        """按项目解析团队运行标识：命中复用，未命中新建一个空团队运行。

        动机：`/team --join` 原先取 team.json 顶层 run_id（跨项目全局单槽），
        任意项目的标签页都会并进最近一次团队运行。项目归属复用
        ``projects_by_run_id``（与 tab 团队框 header 同源），严格相等、不回退
        顶层 project（顶层是跨 run 污染单槽）。

        只认仍有成员归属的 run（get_team_run_ids 口径）：成员全失效的旧 run
        视为该项目团队已解散，重新开一个，避免并进僵尸团队。

        未命中分支等价「开新团队」：force 生成新 run、写入项目与工作目录、
        落 runtime 模板槽（name=项目名，供团队框标题与窗口 _team_name 展示）。
        不登记 leader——leader 由 team_manage(create) 开窗路径或成员补位。

        Args:
            project: 项目名（窗口 _current_project）
            workdir: 团队统一工作目录（空串表示不设置）
            team_name: 团队目录名

        Returns:
            命中的 run_id 或新建的 run_id；project 为空时回退顶层 run
            （无则新建），兼容无项目上下文的旧调用。
        """
        project = str(project or "").strip()
        with self._data_lock:
            data = self._get_team_data(team_name)
            mapping = data.get("projects_by_run_id") or {}
            if project:
                for rid in self.get_team_run_ids(team_name):
                    if mapping.get(rid) == project:
                        return rid
                # 老数据兼容：单团队时代只写顶层 project（无 projects_by_run_id），
                # 顶层项目命中且顶层 run 仍有成员时可安全复用，避免升级后
                # 同一项目凭空多出一个团队框。
                top_run = str(data.get("run_id") or "")
                if (
                    not mapping
                    and top_run
                    and top_run in self.get_team_run_ids(team_name)
                    and str(data.get("project") or "").strip() == project
                ):
                    return top_run
            run_id = self.start_team_run(team_name=team_name, force=bool(project))
            if project:
                self.set_project_for_run_id(project, run_id, team_name=team_name)
                self.set_template_for_run_id(
                    {"name": project, "agents": [], "runtime": True},
                    run_id=run_id,
                    team_name=team_name,
                )
                self.set_team_workdir(workdir or "", run_id=run_id, team_name=team_name)
            return run_id

    # ── 团队级统一项目（一人改项目全员同步）──

    def set_team_project(self, project: str, team_name: str = DEFAULT_TEAM):
        """设置团队级统一项目（写入 team.json **顶层**，与 run_id 平级）

        项目是团队共享状态：任一成员切换项目时写入，供同团队其他成员
        同步应用与恢复路径读取。放顶层而非成员级——_cleanup_stale_members
        清理失效成员时只动 members，不会丢失 project。

        🛡️ 弃用警告：team_name 粒度无法区分同模板多次加载产生的多个团队
        运行（每次 /team --load 都有独立 run_id），多团队并存时 set_team_project
        会互相覆盖。新代码请改用 set_project_for_run_id（按 run_id 粒度）。
        本接口保留仅为向后兼容单团队旧调用方。

        Args:
            project: 项目名（空串表示清除）
        """
        with self._data_lock:
            data = self._get_team_data(team_name)
            if data.get("project") == project:
                return
            data["project"] = project
            self._save_team_data(team_name)

    def get_team_project(self, team_name: str = DEFAULT_TEAM) -> str:
        """获取团队级统一项目（未设置 / 老团队无 project 时返回空串）

        🛡️ 弃用警告：team_name 粒度无法区分多 run_id 团队，新代码请改用
        get_project_for_run_id（按 run_id 粒度）。本接口保留仅为向后兼容。
        """
        with self._data_lock:
            data = self._get_team_data(team_name)
            return data.get("project", "") or ""

    # ── 团队级统一项目（按 run_id 粒度，#5a-fix Plan C）──

    def set_project_for_run_id(self, project: str, run_id: str, team_name: str = DEFAULT_TEAM):
        """按 run_id 粒度设置团队级项目（写入 team.json **顶层**
        ``projects_by_run_id[run_id]``，与 ``run_id`` 平级）。

        设计动机：tab_panel 团队框以 run_id 分组，而旧 set_team_project 以
        team_name（默认 DEFAULT_TEAM）粒度存储——同模板多次加载产生多个
        run_id 时所有团队共享 DEFAULT_TEAM.project，导致多团队并存时
        ``后建团队切项目 → 之前团队框 header icon 被覆盖`` 的 bug。

        本接口以 run_id 粒度存储，与 tab_panel 分组维度对齐；旧 set_team_project
        保留（team_name 粒度）仅为兼容老调用方。

        Args:
            project: 项目名（空串表示清除该 run_id 的项目）
            run_id: 团队运行标识（uuid hex，空串时静默 no-op）
            team_name: 团队名（仅用于定位 team.json 路径，默认 DEFAULT_TEAM）
        """
        if not run_id:
            return
        with self._data_lock:
            data = self._get_team_data(team_name)
            mapping = data.get("projects_by_run_id") or {}
            if mapping.get(run_id) == project:
                return
            # 复制 + 写回，避免多线程下直接改 dict 引发的并发问题
            new_mapping = dict(mapping)
            new_mapping[run_id] = project
            # 先加后裁：keep 含本次写入项不会被淘汰，稳态 ≤32
            new_mapping = self._prune_run_mapping(new_mapping, self._active_keep_set(data, team_name, run_id))
            data["projects_by_run_id"] = new_mapping
            self._save_team_data(team_name)

    def get_project_for_run_id(self, run_id: str, team_name: str = DEFAULT_TEAM) -> str:
        """按 run_id 粒度读取团队级项目（未设置时回退顶层 ``project`` 字段）

        回退策略：``projects_by_run_id`` 不存在该 run_id 时返回顶层 ``project``
        字段值（兼容仅用旧 set_team_project 写入的老团队）。读不到任何值时
        返回空串（与旧 get_team_project 行为一致）。

        Args:
            run_id: 团队运行标识（uuid hex）
            team_name: 团队名（默认 DEFAULT_TEAM）
        """
        with self._data_lock:
            data = self._get_team_data(team_name)
            mapping = data.get("projects_by_run_id") or {}
            if run_id and run_id in mapping:
                return mapping[run_id] or ""
            # 回退：未注册 run_id 或老数据无 projects_by_run_id 时返回顶层 project
            return data.get("project", "") or ""

    # ── 团队级统一工作目录/工作树（一人改工作目录全员同步）──

    def link_origin(self, run_id: str, session_id: str, label: str) -> None:
        """仅首次建队时绑定会话。重放开窗请求不能改变归属或覆盖回执。"""
        if not run_id or not session_id:
            return
        with self._data_lock:
            data = self._get_team_data(self.DEFAULT_TEAM)
            origins = dict(data.get("origins_by_run_id") or {})
            if run_id in origins:
                return
            origins[run_id] = {"session": session_id, "label": label}
            keep = self._active_keep_set(data, self.DEFAULT_TEAM, run_id)
            data["origins_by_run_id"] = self._prune_run_mapping(origins, keep)
            self._save_team_data(self.DEFAULT_TEAM)

    def origin_runs(self, session_id: str) -> dict[str, dict]:
        if not session_id:
            return {}
        with self._data_lock:
            origins = self._get_team_data(self.DEFAULT_TEAM).get("origins_by_run_id") or {}
            return {rid: dict(info) for rid, info in origins.items() if info.get("session") == session_id}

    def origin_session(self, run_id: str) -> str:
        with self._data_lock:
            origins = self._get_team_data(self.DEFAULT_TEAM).get("origins_by_run_id") or {}
            return origins.get(run_id, {}).get("session", "")

    def _record_origin_reply(self, mail: dict, result: str) -> None:
        # 收件人必须仍是该运行的 leader，只保存最近一条回执，原文保留在邮箱。
        run_id = mail.get("to_run_id")
        sid = mail.get("origin_session")
        if not sid or not run_id or not result.strip():
            return
        data = self._get_team_data(self.DEFAULT_TEAM)
        info = data.get("origins_by_run_id", {}).get(run_id)
        member = data.get("members", {}).get(mail.get("to_window"), {})
        if not info or info.get("session") != sid or member.get("run_id") != run_id:
            return
        if self.get_leader_window_id(run_id=run_id) != mail["to_window"] or info.get("mail_id") == mail["id"]:
            return
        info.update(mail_id=mail["id"], reply=result[:4096], subject=mail.get("subject", ""))
        self._save_team_data(self.DEFAULT_TEAM)

    def set_team_workdir(
        self,
        workdir: str,
        run_id: str = "",
        team_name: str = DEFAULT_TEAM,
    ):
        """设置团队级统一工作目录/工作树

        run_id 非空时写入 team.json ``workdirs_by_run_id[run_id]``（与
        projects_by_run_id 平级，#5a-fix Plan C 同款粒度）；run_id 为空时
        写入顶层 ``workdir`` 字段（兼容老调用方）。

        🐛 run_id 粒度修复：旧版仅顶层单槽且持久化——上次团队运行残留的
        旧工作目录（其他项目/已删 worktree 路径）被后续 join 路径读到后
        套到成员窗口当前项目上（"标签页工作路径与当前项目不匹配"根因）。

        Args:
            workdir: 工作目录绝对路径（空串表示清除）
            run_id: 团队运行标识（uuid hex，空串时回退顶层兼容行为）
            team_name: 团队名（仅用于定位 team.json 路径，默认 DEFAULT_TEAM）
        """
        with self._data_lock:
            data = self._get_team_data(team_name)
            if run_id:
                mapping = data.get("workdirs_by_run_id") or {}
                if mapping.get(run_id) == workdir:
                    return
                new_mapping = dict(mapping)
                new_mapping[run_id] = workdir
                # 先加后裁：keep 含本次写入项不会被淘汰，稳态 ≤32
                new_mapping = self._prune_run_mapping(new_mapping, self._active_keep_set(data, team_name, run_id))
                data["workdirs_by_run_id"] = new_mapping
                self._save_team_data(team_name)
                return
            # 兼容：无 run_id 时维持旧顶层行为
            if data.get("workdir") == workdir:
                return
            data["workdir"] = workdir
            self._save_team_data(team_name)

    def get_team_workdir(self, run_id: str = "", team_name: str = DEFAULT_TEAM) -> str:
        """获取团队级统一工作目录/工作树

        run_id 非空时按 ``workdirs_by_run_id[run_id]`` 读取；**未命中不回退
        顶层**——顶层是跨 run_id 的污染单槽（历史残留值会串台到新团队），
        未命中返回空串，调用方回退 _sync_working_directory 从项目 DB 取
        权威值。run_id 为空时读取顶层 ``workdir``（兼容老数据）。

        Args:
            run_id: 团队运行标识（uuid hex，空串时读顶层兼容行为）
            team_name: 团队名（默认 DEFAULT_TEAM）
        """
        with self._data_lock:
            data = self._get_team_data(team_name)
            if run_id:
                mapping = data.get("workdirs_by_run_id") or {}
                if run_id in mapping:
                    return mapping[run_id] or ""
                return ""
            return data.get("workdir", "") or ""

    # ── 邮件系统 ─────────────────────────────────────

    def _task_list(self, window_id, team_name):
        member = self._get_team_data(team_name).get("members", {}).get(window_id)
        if not member:
            raise ValueError("仅团队成员可访问团队任务清单")
        scope = member.get("run_id", "")
        key = (team_name, scope)
        digest = hashlib.sha256(scope.encode()).hexdigest()
        path = self._team_dir(team_name) / "tasks" / f"{digest}.json"
        if key not in self._task_lists:
            # 有损坏的任务文件时上报错误，避免下一次写入覆盖整份清单。
            board = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"version": 0, "items": {}}
            if "last_id" not in board:
                board["last_id"] = max((int(t.removeprefix("T-")) for t in board["items"]), default=0)
            has_change_log = "changes" in board
            board.setdefault("changes", [])
            if "changes_floor_version" not in board:
                if has_change_log and board["changes"]:
                    board["changes_floor_version"] = min(
                        int(change.get("version", board["version"])) for change in board["changes"]
                    )
                else:
                    board["changes_floor_version"] = board["version"]
            for task in board["items"].values():
                task.setdefault("progress", 100 if task["status"] == "completed" else None)
                task.setdefault("depends_on", [])
            self._task_lists[key] = board
        return key, path, self._task_lists[key]

    def get_team_progress(self, window_id: str, known_version=None, team_name: str = DEFAULT_TEAM):
        """输入区只取计数。写入期间或版本没变时跳过刷新，不复制任务说明与操作历史。"""
        if not self._data_lock.acquire(blocking=False):
            return None
        try:
            key, _, board = self._task_list(window_id, team_name)
            if board["version"] == known_version:
                return None
            tasks = board["items"].values()
            return {
                "run_id": key[1],
                "version": board["version"],
                "total": len(tasks),
                "completed": sum(t["status"] == "completed" for t in tasks),
                "blocked": sum(t["status"] == "blocked" for t in tasks),
            }
        finally:
            self._data_lock.release()

    def get_team_tasks(
        self,
        window_id: str,
        known_version=None,
        team_name: str = DEFAULT_TEAM,
        *,
        task_id: str | None = None,
        status: str | None = None,
        assignee: str | None = None,
        limit: int | None = None,
        offset: int = 0,
        include_history: bool = True,
        newest_first: bool = False,
        since_version: int | None = None,
    ):
        """读取团队任务，支持工具侧筛选分页并保留看板旧调用行为。"""
        with self._data_lock:
            key, _, board = self._task_list(window_id, team_name)
            version = board["version"]
            if task_id is not None and (not isinstance(task_id, str) or not task_id.strip()):
                raise ValueError("task_id 不能为空")
            if status is not None and status not in ("pending", "in_progress", "blocked", "completed"):
                raise ValueError("状态应为 pending / in_progress / blocked / completed")
            if assignee is not None and not isinstance(assignee, str):
                raise ValueError("assignee 必须是字符串")
            if type(offset) is not int or offset < 0:
                raise ValueError("offset 必须是非负整数")
            if limit is not None and (type(limit) is not int or limit < 1):
                raise ValueError("limit 必须是正整数")
            if since_version is not None and (type(since_version) is not int or since_version < 0):
                raise ValueError("since_version 必须是非负整数")

            changes = None
            changes_complete = True
            delta_query = since_version is not None and not any(
                value is not None for value in (task_id, status, assignee)
            )
            if delta_query:
                changes_floor_version = int(board.get("changes_floor_version", version))
                changes_complete = changes_floor_version <= since_version <= version
                raw_changes = board.get("changes", [])
                changes = deepcopy([item for item in raw_changes if item.get("version", 0) > since_version])

            if delta_query:
                items = []
                total = 0
            elif (
                version == known_version
                and not any(value is not None for value in (task_id, status, assignee, limit))
                and offset == 0
                and include_history
                and not newest_first
            ):
                items = None
                total = len(board["items"])
            else:
                if newest_first:
                    task_ids = sorted(
                        board["items"],
                        key=lambda value: (
                            float(
                                board["items"][value].get("updated_at")
                                or board["items"][value].get("created_at")
                                or 0
                            ),
                            int(value[2:]),
                        ),
                        reverse=True,
                    )
                else:
                    task_ids = sorted(board["items"], key=lambda value: int(value[2:]))
                items = []
                for tid in task_ids:
                    task = board["items"][tid]
                    if task_id is not None and tid != task_id.strip():
                        continue
                    if status is not None and task.get("status") != status:
                        continue
                    if assignee is not None and not member_ident_matches(
                        {"agent_name": task.get("owner", ""), "window_id": task.get("window", "")},
                        assignee,
                    ):
                        continue
                    item = deepcopy(task)
                    if not include_history:
                        item.pop("assignment_history", None)
                    if task.get("depends_on"):
                        item["ready"] = self._task_dependencies_ready(task, board["items"])
                    items.append(item)
                total = len(items)
                if offset:
                    items = items[offset:]
                if limit is not None:
                    items = items[:limit]
            return {
                "run_id": key[1],
                "label": self.get_team_label_by_run(key[1], team_name),
                "members": len(self.get_members(team_name, run_id=key[1])),
                "version": version,
                "items": items,
                "total": total,
                "changes": changes,
                "changes_complete": changes_complete,
            }

    def read_team_mail(
        self,
        window_id: str,
        mail_id: str,
        offset: int = 0,
        limit: int = 4000,
        team_name: str = DEFAULT_TEAM,
    ) -> dict:
        """分页读取当前成员邮箱中的一封邮件正文。"""
        if not isinstance(mail_id, str) or not mail_id.startswith("mail_") or Path(mail_id).name != mail_id:
            raise ValueError("无效邮件编号")
        if type(offset) is not int or offset < 0:
            raise ValueError("offset 必须是非负整数")
        if type(limit) is not int or not 1 <= limit <= 8000:
            raise ValueError("limit 必须是 1 到 8000 之间的整数")
        with self._data_lock:
            if not self.is_team_member(window_id, team_name):
                raise ValueError("仅团队成员可读取团队邮件")
            path = self._mailbox_dir(team_name, window_id) / f"{mail_id}.json"
            mail = self._read_json(path)
            if not mail or mail.get("to_window") != window_id:
                raise ValueError("当前邮箱中没有这封邮件")
            body = str(mail.get("body", mail.get("subject", "")))
            text = body[offset : offset + limit]
            next_offset = offset + len(text)
            return {
                "id": mail_id,
                "from": member_label(mail.get("from_agent", "?"), mail.get("from_window", "?")),
                "subject": mail.get("subject", ""),
                "offset": offset,
                "next": next_offset if next_offset < len(body) else None,
                "text": text,
            }

    def _commit_task_list(self, key, path, board):
        self._write_json(path, board)
        self._task_lists[key] = board

    @staticmethod
    def _task_dependencies_ready(task: dict, items: dict) -> bool:
        return all(items.get(task_id, {}).get("status") == "completed" for task_id in task.get("depends_on", []))

    @staticmethod
    def _append_task_change(
        board: dict,
        version: int,
        task_id: str,
        task: dict | None,
        items: dict,
        deleted: bool = False,
    ) -> tuple[list[dict], int]:
        changes = list(board.get("changes", []))
        changes_floor_version = int(board.get("changes_floor_version", board.get("version", 0)))
        change = {"version": version, "id": task_id, "deleted": deleted}
        if task is not None:
            keys = (
                "id",
                "status",
                "progress",
                "owner",
                "window",
                "completed_by",
                "completed_by_window",
                "depends_on",
                "blocked_reason",
            )
            snapshot = {key: deepcopy(task[key]) for key in keys if key in task}
            snapshot["title"] = str(task.get("title", ""))[:160]
            if task.get("depends_on"):
                snapshot["ready"] = TeamManager._task_dependencies_ready(task, items)
            change["task"] = snapshot
        changes.append(change)
        if len(changes) > 256:
            dropped = changes[:-256]
            changes_floor_version = max(
                changes_floor_version,
                max(int(item.get("version", changes_floor_version)) for item in dropped),
            )
        return changes[-256:], changes_floor_version

    def _deliver_assignment(self, key, path, board, delivery_key):
        # 发件箱随任务原子落盘。重试使用相同的邮件 ID，保留已消费邮件的状态。
        mail = board["outbox"][delivery_key]
        task = board.get("items", {}).get(mail.get("team_task_id"), {})
        if mail.get("assignment") and task and not self._task_dependencies_ready(task, board.get("items", {})):
            return False
        dest = self._mailbox_dir(key[0], mail["to_window"]) / f"{mail['id']}.json"
        if not dest.exists() and mail.get("completion_report"):
            # 补投前重新定位本团队的队长。已经交付的旧邮件不跨接任者重放。
            leader = self.get_leader_window_id(key[0], run_id=key[1])
            if not leader:
                raise OSError("团队当前没有队长")
            if leader != mail["to_window"]:
                # 收件人变更必须先持久化。若写信后、清理发件箱前中断，重启可按原编号查到该信。
                mail = dict(mail, to_window=leader, to_agent=self.get_member_agent_name(leader, key[0]))
                board = {**board, "outbox": {**board["outbox"], delivery_key: mail}}
                self._commit_task_list(key, path, board)
                dest = self._mailbox_dir(key[0], leader) / f"{mail['id']}.json"
        if not dest.exists() and not (mail.get("completion_report") and mail["to_window"] == mail["from_window"]):
            if not any(m["window_id"] == mail["to_window"] for m in self.get_members(key[0], run_id=key[1])):
                raise OSError("收件人当前不在此团队")
            self._write_mail(key[0], mail["to_window"], mail)
        remaining = dict(board["outbox"])
        del remaining[delivery_key]
        self._commit_task_list(key, path, {**board, "outbox": remaining})
        return True

    def retry_assignment_notifications(self, window_id, team_name=DEFAULT_TEAM):
        """由成员现有的邮箱监听定时器补投，包括进程重启前已提交的指派。"""
        with self._data_lock:
            if not self.is_team_member(window_id, team_name):
                return
            key, path, board = self._task_list(window_id, team_name)
            for tid, mail in list(board.get("outbox", {}).items()):
                if mail["to_window"] == window_id or (
                    mail.get("completion_report") and self.get_leader_window_id(team_name, run_id=key[1]) == window_id
                ):
                    self._deliver_assignment(key, path, self._task_lists[key], tid)

    @staticmethod
    def _assignment_text(task: dict) -> dict:
        title = task["title"]
        description = task.get("description")
        return {
            "subject": f"任务指派 · {task['id']} · {title}"[:80],
            "body": f"{title}\n\n{description}" if description else title,
        }

    def _record_assignment(self, task, previous, window_id, actor, now, key, outbox):
        """一次负责人变更对应一条记录。两个收件人的通知可独立补投。"""
        tid = task["id"]
        old = previous or {}
        prior_wid = old.get("window", "")
        next_wid = task["window"]
        mid = self._next_mail_id()
        event = {
            "id": mid,
            "at": now,
            "by": actor,
            "by_window": window_id,
            "from_owner": old.get("owner", ""),
            "from_window": prior_wid,
            "to_owner": task["owner"],
            "to_window": next_wid,
        }
        task["assignment_history"] = [*task.get("assignment_history", []), event]
        common = {
            "type": "task",
            "team_name": key[0],
            "team_task_id": tid,
            "from_run_id": key[1],
            "to_run_id": key[1],
            "from_window": window_id,
            "from_agent": actor,
            "status": "pending",
            "created_at": now,
            "result": "",
        }
        outbox.pop(tid, None)
        task.pop("assignment_mail_id", None)
        if next_wid:
            outbox.pop(f"{tid}:release:{next_wid}", None)
            if next_wid != window_id and task["status"] != "completed":
                task["assignment_mail_id"] = mid
                outbox[tid] = dict(
                    common,
                    id=mid,
                    assignment=True,
                    to_window=next_wid,
                    to_agent=task["owner"],
                    **self._assignment_text(task),
                )
        if prior_wid and any(m["window_id"] == prior_wid for m in self.get_members(key[0], run_id=key[1])):
            target = member_label(task["owner"], next_wid) if next_wid else "待认领"
            outbox[f"{tid}:release:{prior_wid}"] = dict(
                common,
                id=self._next_mail_id(),
                release_event=mid,
                to_window=prior_wid,
                to_agent=old["owner"],
                subject=f"负责人变更 · {tid}",
                body=f"{actor} 已将「{task['title']}」的负责人从 {member_label(old['owner'], prior_wid)} 改为 {target}。请停止按原指派继续执行。",
            )

    def _record_completion_report(self, task, window_id, actor, now, key, outbox):
        """完成记录与回信使用同一份任务快照。重放已有回执不会再生成邮件。"""
        leader = self.get_leader_window_id(key[0], run_id=key[1])
        if not leader:
            raise ValueError("团队当前没有队长，暂时无法交付汇报")
        if leader == window_id:
            return
        tid = task["id"]
        task["report_mail_id"] = self._next_mail_id()
        outbox[f"{tid}:report"] = {
            "id": task["report_mail_id"],
            "type": "task",
            "completion_report": True,
            "team_name": key[0],
            "team_task_id": tid,
            "from_run_id": key[1],
            "to_run_id": key[1],
            "from_window": window_id,
            "from_agent": actor,
            "to_window": leader,
            "to_agent": self.get_member_agent_name(leader, key[0]),
            "subject": f"交付汇报 · {tid} · {task['title']}"[:80],
            "body": "任务已完成，进度 100%。\n" + task["report"],
            "status": "pending",
            "created_at": now,
            "result": "",
        }

    def save_team_task(
        self,
        window_id: str,
        *,
        task_id=None,
        title=None,
        description=None,
        report=None,
        assignee=None,
        status=None,
        progress=None,
        depends_on=None,
        blocked_reason=None,
        action=None,
        team_name: str = DEFAULT_TEAM,
    ):
        """在团队锁内认领、验证并提交变更，返回负责人的实际投递结果。"""
        with self._data_lock:
            key, path, board = self._task_list(window_id, team_name)
            items = dict(board["items"])
            last_id = board["last_id"]
            outbox = dict(board.get("outbox", {}))
            now = time.time()
            actor = self.get_member_agent_name(window_id, team_name)
            action = action or ("create" if task_id is None else "update")
            if action not in ("create", "update", "claim", "delete"):
                raise ValueError("未知团队任务操作")
            if depends_on is not None:
                if not isinstance(depends_on, list) or any(not isinstance(dep, str) for dep in depends_on):
                    raise ValueError("depends_on 必须是任务编号数组")
                depends_on = list(dict.fromkeys(dep.strip() for dep in depends_on))
                if any(not dep for dep in depends_on):
                    raise ValueError("depends_on 中的任务编号不能为空")
            if blocked_reason is not None and (not isinstance(blocked_reason, str) or len(blocked_reason) > 500):
                raise ValueError("blocked_reason 必须是 500 字以内的字符串")
            previous = None
            if action == "create":
                if task_id is not None or not isinstance(title, str) or not title.strip():
                    raise ValueError("创建任务需要标题，编号由团队分配")
                last_id += 1
                task_id = f"T-{last_id:03d}"
                task = {
                    "id": task_id,
                    "status": "pending",
                    "progress": 0,
                    "owner": "",
                    "window": "",
                    "created_at": now,
                    "created_by": actor,
                    "depends_on": [],
                }
            else:
                if not isinstance(task_id, str) or task_id not in items:
                    raise ValueError("请指定本团队已有的任务编号")
                previous = items[task_id]
                task = dict(previous)
            if report is not None:
                if action != "update" or status != "completed":
                    raise ValueError("交付汇报只能在更新为 completed 时填写")
                if not isinstance(report, str) or not report.strip() or len(report) > 4000:
                    raise ValueError("交付汇报必须是 1 至 4000 字的字符串")
                if task["window"] != window_id or assignee is not None:
                    raise ValueError("只有本任务当前负责人可提交汇报，不能同时改派")
                task["report"] = report.strip()
            if action in ("claim", "delete") and any(
                v is not None for v in (title, description, assignee, status, progress, depends_on, blocked_reason)
            ):
                raise ValueError("认领和删除仅需 task_id")
            if action == "delete":
                dependents = [item["id"] for item in items.values() if task_id in item.get("depends_on", [])]
                if dependents:
                    raise ValueError(f"仍有任务依赖此任务，需先解除依赖: {', '.join(dependents)}")
                del items[task_id]
                outbox = {k: m for k, m in outbox.items() if m["team_task_id"] != task_id}
                version = board["version"] + 1
                changes, changes_floor_version = self._append_task_change(
                    board, version, task_id, None, items, deleted=True
                )
                self._commit_task_list(
                    key,
                    path,
                    {
                        **board,
                        "items": items,
                        "outbox": outbox,
                        "version": version,
                        "changes": changes,
                        "changes_floor_version": changes_floor_version,
                    },
                )
                return {"id": task_id, "deleted": True, "changed": True, "outcome": "deleted"}
            if depends_on is not None:
                if task_id in depends_on:
                    raise ValueError("任务不能依赖自身")
                missing = [dep for dep in depends_on if dep not in items]
                if missing:
                    raise ValueError(f"依赖任务不存在: {', '.join(missing)}")

                def visit_dependency(dep_id: str, visiting: set[str]) -> bool:
                    if dep_id == task_id:
                        return True
                    if dep_id in visiting:
                        return False
                    visiting.add(dep_id)
                    return any(
                        visit_dependency(child, visiting.copy())
                        for child in items.get(dep_id, {}).get("depends_on", [])
                    )

                if any(visit_dependency(dep, set()) for dep in depends_on):
                    raise ValueError("任务依赖不能形成循环")
                if previous and depends_on != previous.get("depends_on", []) and previous.get("assignment_mail_id"):
                    raise ValueError("已指派任务不能再修改前置依赖")
                task["depends_on"] = depends_on
            if blocked_reason is not None:
                if blocked_reason.strip():
                    task["blocked_reason"] = blocked_reason.strip()
                else:
                    task.pop("blocked_reason", None)
            if action == "claim":
                if task["status"] == "completed":
                    raise ValueError("任务已完成并锁定")
                if not self._task_dependencies_ready(task, items):
                    raise ValueError("前置任务尚未完成，当前任务暂不可认领")
                if task["window"] and task["window"] != window_id:
                    if any(m["window_id"] == task["window"] for m in self.get_members(team_name, run_id=key[1])):
                        raise ValueError(f"任务已由 {member_label(task['owner'], task['window'])} 负责")
                task.update(owner=actor, window=window_id)
                if task["status"] == "pending":
                    task["status"] = "in_progress"
            if title is not None:
                if not isinstance(title, str) or not title.strip():
                    raise ValueError("任务标题不能为空")
                task["title"] = title.strip()
            if description is not None:
                if not isinstance(description, str) or len(description) > 4000:
                    raise ValueError("任务说明必须是 4000 字以内的字符串")
                if description.strip():
                    task["description"] = description.strip()
                else:
                    task.pop("description", None)
            if status is not None:
                if status not in ("pending", "in_progress", "completed", "blocked"):
                    raise ValueError("状态应为 pending / in_progress / completed / blocked")
                task["status"] = status
                if status != "blocked":
                    task.pop("blocked_reason", None)
            if progress is not None:
                if type(progress) is not int or not 0 <= progress <= 100:
                    raise ValueError("进度必须是 0 到 100 的整数")
                if (progress == 100) != (task["status"] == "completed"):
                    raise ValueError("100% 对应 completed 状态，请同时设置完成状态")
                task["progress"] = progress
                if progress and status is None and task["status"] == "pending":
                    task["status"] = "in_progress"
            if task["status"] == "completed":
                task["progress"] = 100
            if task["status"] in ("in_progress", "completed") and not self._task_dependencies_ready(task, items):
                raise ValueError("前置任务尚未完成，当前任务不能开始或完成")
            if assignee is not None:
                if assignee:
                    matches = [
                        m
                        for m in self.get_members(team_name, run_id=key[1])
                        if member_ident_matches(m, assignee)
                    ]
                    if len(matches) != 1:
                        raise ValueError("请选择唯一的本团队负责人，可用 角色@短ID 指定")
                    task.update(owner=matches[0]["agent_name"], window=matches[0]["window_id"])
                else:
                    task.update(owner="", window="")
            if task == previous:
                receipt = deepcopy(task)
                receipt.update(changed=False, outcome="already_completed" if status == "completed" else "unchanged")
                if any(m["team_task_id"] == task_id for m in outbox.values()):
                    receipt["notification"] = "queued"
                elif task.get("report_mail_id"):
                    receipt["notification"] = "sent"
                return receipt
            if previous and previous["status"] == "completed":
                raise ValueError("任务已完成并锁定")
            if task["status"] == "completed":
                task.update(completed_by=actor, completed_by_window=window_id, completed_at=now)
                if report is not None:
                    self._record_completion_report(task, window_id, actor, now, key, outbox)
            if task["window"] != (previous or {}).get("window", ""):
                self._record_assignment(task, previous, window_id, actor, now, key, outbox)
            elif task_id in outbox and (description is not None or title is not None):
                # 前置项尚未完成或等待补投时，更新同一封邮件，保留其去重编号。
                outbox[task_id] = {**outbox[task_id], **self._assignment_text(task)}
            if task["status"] == "completed":
                outbox.pop(task_id, None)
                task.pop("assignment_mail_id", None)
            task["updated_at"] = now
            items[task_id] = task
            version = board["version"] + 1
            changes, changes_floor_version = self._append_task_change(board, version, task_id, task, items)
            for dependent_id, dependent in items.items():
                if dependent_id == task_id:
                    continue
                was_ready = self._task_dependencies_ready(dependent, board["items"])
                is_ready = self._task_dependencies_ready(dependent, items)
                if was_ready != is_ready:
                    changes, changes_floor_version = self._append_task_change(
                        {**board, "changes": changes, "changes_floor_version": changes_floor_version},
                        version,
                        dependent_id,
                        dependent,
                        items,
                    )
            updated = {
                **board,
                "version": version,
                "items": items,
                "last_id": last_id,
                "outbox": outbox,
                "changes": changes,
                "changes_floor_version": changes_floor_version,
            }
            self._commit_task_list(key, path, updated)
            receipt = deepcopy(task)
            receipt.update(
                changed=True,
                outcome="completed"
                if task["status"] == "completed"
                else {"create": "created", "claim": "claimed", "update": "updated"}[action],
            )
            if task.get("depends_on") and not self._task_dependencies_ready(task, items):
                receipt["waiting_for"] = [
                    dep for dep in task["depends_on"] if items.get(dep, {}).get("status") != "completed"
                ]
            for delivery_key, mail in list(outbox.items()):
                try:
                    delivered = self._deliver_assignment(key, path, self._task_lists[key], delivery_key)
                    if delivery_key in (task_id, f"{task_id}:report"):
                        receipt["notification"] = "sent" if delivered else "waiting"
                except OSError as exc:
                    logger.warning(f"[TeamTask] {mail['team_task_id']} 的通知等待重试: {exc}")
                    if mail["team_task_id"] == task_id:
                        receipt["notification"] = "queued"
            return receipt

    def _is_current_assignment(self, mail, window_id, team_name):
        if mail.get("to_run_id") and mail["to_run_id"] != self.get_member_run_id(window_id, team_name):
            return False
        if not mail.get("assignment") and not mail.get("release_event"):
            return True
        with self._data_lock:
            if not self.is_team_member(window_id, team_name):
                return False
            key, _, board = self._task_list(window_id, team_name)
            task = board["items"].get(mail["team_task_id"], {})
            if key[1] != mail["to_run_id"] or not task:
                return False
            if mail.get("release_event"):
                latest = next(
                    (e for e in reversed(task.get("assignment_history", [])) if e["from_window"] == window_id), None
                )
                return bool(latest and task["window"] != window_id and latest["id"] == mail["release_event"])
            return task.get("assignment_mail_id") == mail["id"]

    def _check_mail_task(self, task_id, from_window, team_name):
        with self._data_lock:
            _, _, board = self._task_list(from_window, team_name)
            if task_id not in board["items"]:
                raise ValueError("关联任务必须属于发件人所在团队")

    def pending_permission_count(self):
        with self._data_lock:
            return len(self.permissions._pending)

    def review_permission(self, actor: str, request_id: str, decision: str, reason: str = "") -> None:
        """仅通过工具的执行会话答复一个尚在等待的请求。"""
        self.permissions.decide(actor, request_id, decision, reason)

    def _next_mail_id(self) -> str:
        return f"mail_{int(time.time() * 1000)}_{os.urandom(3).hex()}"

    def send_task(
        self,
        from_window: str,
        from_agent: str,
        to_identifier: str,  # agent_name 或 agent_name@window_id
        task_description: str,
        team_name: str = DEFAULT_TEAM,
        from_run_id: str = "",
        to_run_id: str = "",
        task_id: str = "",
        origin_session: str = "",
    ) -> Optional[str]:
        """发送任务邮件给队友

        🛡️ M1（user 拍板放行+打标）：from_run_id / to_run_id 写入 mail dict
        以便跨团队消息在 UI/历史面板可追溯；老调用不传 → 空串（向后兼容）。

        Returns:
            邮件 ID，失败返回 None
        """
        member_sender = self.is_team_member(from_window, team_name)
        sender_run = self.get_member_run_id(from_window, team_name) if member_sender else None
        target = self.find_member(to_identifier, team_name, run_id=sender_run)
        if not target:
            return None

        mail_id = self._next_mail_id()
        mail = {
            "id": mail_id,
            "type": "task",
            "team_name": team_name,  # 🛡️ F5（T4 Bug12）：邮件归属团队，多团队场景可追溯
            "from_window": from_window,
            "from_agent": from_agent,
            "to_window": target["window_id"],
            "to_agent": target["agent_name"],
            # 🛡️ M1：跨团队消息追溯字段——非空时写 mail dict，便于历史面板
            # / 接收方 UI 展示「⚠ 跨团队消息」标识。
            "from_run_id": sender_run if member_sender else from_run_id,
            "to_run_id": target.get("run_id", to_run_id),
            "subject": task_description[:80],
            "body": task_description,
            "status": "pending",
            "result": "",
            "created_at": time.time(),
        }

        if origin_session and not member_sender and team_name == self.DEFAULT_TEAM:
            run_id = mail["to_run_id"]
            if to_run_id and to_run_id != run_id:
                return None
            if (
                run_id and self.origin_session(run_id) == origin_session
                and self.get_leader_window_id(run_id=run_id) == mail["to_window"]
            ):
                mail["origin_session"] = origin_session
        if task_id:
            self._check_mail_task(task_id, from_window, team_name)
            mail["team_task_id"] = task_id
        with self._data_lock:
            # 解析目标后窗口可能已离队或开启新任务。落盘前重新核验，避免投递到新运行。
            live = self._get_team_data(team_name).get("members", {}).get(mail["to_window"])
            if not live or live.get("run_id", "") != mail["to_run_id"] or live["agent_name"] != mail["to_agent"]:
                return None
            if to_run_id and live.get("run_id") != to_run_id:
                return None
            if mail.get("origin_session") and self.get_leader_window_id(run_id=mail["to_run_id"]) != mail["to_window"]:
                return None
            self._write_mail(team_name, mail["to_window"], mail)
        return mail_id

    def send_task_broadcast(
        self,
        subject: str,
        body: str,
        targets: Optional[List[str]] = None,
        exclude_self: bool = True,
        team_name: str = DEFAULT_TEAM,
        from_window: str = "",
        task_id: str = "",
    ) -> Dict[str, Any]:
        """群发任务邮件（任意成员/外部窗口可发）——逐目标独立 mail_id

        发件人=from_window（工具层透传调用方窗口）；缺省/为空时回落
        team.json 顶层 leader_window_id（兼容旧调用），两者皆空 → 全部
        skipped。跨团队打标逐目标判定（to_run_id 各自现查，不混用单目标值）。

        Args:
            subject: 邮件主题（body 前 80 字符兜底）
            body: 邮件正文
            targets: 目标标识符列表（agent_name 或 agent_name@window_id）；
                None 或含 "*" 时展开为全队成员。agent_name 展开为该名的
                **全部**成员（同名单发 find_member 只取第一个的坑在此绕开）。
            exclude_self: True 时跳过发送者自身（记入 skipped）。
            team_name: 团队名（仅定位 team.json，全链路 DEFAULT_TEAM）
            from_window: 发件人窗口 ID；空则回落 leader_window_id

        Returns:
            {"sent": [{identifier, mail_id, to_run_id, cross_team}, ...],
             "skipped": [(identifier, reason), ...]}；离线成员（不在 members 表）
            记 skipped，不抛异常。
        """
        sender_wid = str(from_window or "").strip() or self.get_leader_window_id(team_name)
        if not sender_wid:
            return {"sent": [], "skipped": [("*", "无法确定发件窗口（未传 from_window 且团队未登记 leader）")]}
        from_agent = self.get_member_agent_name(sender_wid, team_name) or "user"
        from_run_id = self.get_member_run_id(sender_wid, team_name)

        if task_id:
            self._check_mail_task(task_id, sender_wid, team_name)
        scope = from_run_id if self.is_team_member(sender_wid, team_name) else None
        members = self.get_members(team_name, run_id=scope)

        # ── 展开目标（agent_name 展开为全部同名成员）──
        resolved: List[Dict[str, Any]] = []
        skipped: List[tuple] = []
        if not targets or "*" in targets:
            resolved = list(members)
            for ident in targets or []:
                if ident != "*":
                    skipped.append((ident, "已展开全队，忽略额外目标"))
        else:
            for ident in targets:
                if "@" in ident:
                    m = self.find_member(ident, team_name)
                    if m:
                        resolved.append(m)
                    else:
                        skipped.append((ident, "未找到成员（可能已离线/被清理）"))
                else:
                    matched = [m for m in members if m.get("agent_name") == ident]
                    if matched:
                        resolved.extend(matched)
                    else:
                        skipped.append((ident, "未找到同名成员"))

        # 去重（多标识符可命中同一成员）+ 排除自己
        seen_wids: set = set()
        sent: List[Dict[str, Any]] = []
        for m in resolved:
            wid = m.get("window_id", "")
            if not wid or wid in seen_wids:
                continue
            seen_wids.add(wid)
            if exclude_self and wid == sender_wid:
                skipped.append((wid, "跳过发送者自身"))
                continue

            to_run_id = self.get_member_run_id(wid, team_name)
            this_mail_id = self._next_mail_id()
            mail = {
                "id": this_mail_id,
                "type": "task",
                "team_name": team_name,
                "from_window": sender_wid,
                "from_agent": from_agent,
                "to_window": wid,
                "to_agent": m.get("agent_name", ""),
                "from_run_id": from_run_id,
                "to_run_id": to_run_id,
                "subject": (subject or body)[:80],
                "body": body,
                "status": "pending",
                "result": "",
                "created_at": time.time(),
            }
            if task_id:
                mail["team_task_id"] = task_id
            self._write_mail(team_name, wid, mail)
            sent.append(
                {
                    "identifier": member_label(mail["to_agent"], wid),
                    "mail_id": this_mail_id,
                    "to_run_id": to_run_id,
                    "cross_team": bool(from_run_id and to_run_id and from_run_id != to_run_id),
                }
            )

        return {"sent": sent, "skipped": skipped}

    def send_reply(
        self,
        original_mail_id: str,
        from_window: str,
        from_agent: str,
        to_window: str,
        to_agent: str,
        result: str,
        success: bool = True,
        team_name: str = DEFAULT_TEAM,
    ) -> Optional[str]:
        """发送回复邮件"""
        mail_id = self._next_mail_id()
        mail = {
            "id": mail_id,
            "type": "reply",
            "team_name": team_name,  # 🛡️ F5（T4 Bug12）：邮件归属团队，多团队场景可追溯
            "reply_to": original_mail_id,
            "from_run_id": self.get_member_run_id(from_window, team_name),
            "to_run_id": self.get_member_run_id(to_window, team_name),
            "from_window": from_window,
            "from_agent": from_agent,
            "to_window": to_window,
            "to_agent": to_agent,
            "subject": f"Re: 任务结果 ({'完成' if success else '失败'})",
            "body": result,
            "status": "done",
            "result": result,
            "success": success,
            "created_at": time.time(),
        }

        # 自动回复可能晚于原邮件离开泳道的当前页，独立保留团队任务归属。
        if original_mail_id.startswith("mail_") and Path(original_mail_id).name == original_mail_id:
            original = self._read_json(self._mailbox_dir(team_name, from_window) / f"{original_mail_id}.json")
            if original.get("team_task_id"):
                mail["team_task_id"] = original["team_task_id"]
                mail["task_run_id"] = original.get("from_run_id", "")
        self._write_mail(team_name, to_window, mail)
        return mail_id

    def _write_mail(self, team_name: str, window_id: str, mail: dict):
        with self._data_lock:
            self._write_json(self._mailbox_dir(team_name, window_id) / f"{mail['id']}.json", mail)
            key = (team_name, window_id)
            self._mailbox_versions[key] = self._mailbox_versions.get(key, 0) + 1

            if key not in self._mail_changes:
                self._mail_changes[key] = deque(maxlen=256)
            self._mail_changes[key].append(mail["id"])

    def get_task_board_snapshot(
        self, known: dict, team_name: str = DEFAULT_TEAM, *, incremental: bool = False, defer_full: bool = False
    ) -> dict:
        """返回活跃成员与有变动的收件箱。先取版本再读盘，并发更新会在下一次刷新补齐。"""
        with self._data_lock:
            members = [dict(m) for m in self.get_members(team_name)]
            versions = {
                m["window_id"]: (m.get("joined_at"), self._mailbox_versions.get((team_name, m["window_id"]), 0))
                for m in members
            }
            full = []
            patches = {}
            for wid, version in versions.items():
                previous = known.get(wid)
                if previous == version:
                    continue
                changes = self._mail_changes.get((team_name, wid))
                if incremental and previous and previous[0] == version[0] and changes:
                    count = version[1] - previous[1]
                    if 0 < count <= len(changes):
                        patches[wid] = dict.fromkeys(list(changes)[-count:])
                        continue
                full.append(wid)
        files = {}
        if defer_full:
            for wid in full:
                files[wid] = [p.stem for p in self._mailbox_dir(team_name, wid).glob("mail_*.json")]
        changed = {} if defer_full else {wid: self.get_mailbox_mails(wid, team_name) for wid in full}
        for wid, ids in patches.items():
            directory = self._mailbox_dir(team_name, wid)
            changed[wid] = [mail for mid in ids if (mail := self._read_json(directory / f"{mid}.json"))]
        return {"members": members, "versions": versions, "mailboxes": changed, "replace": full, "files": files}

    def read_board_mail_page(self, files: dict, team_name: str = DEFAULT_TEAM) -> dict:
        """只打开索引中的指定页；窗口与文件名均限制为单个路径组件。"""
        with self._data_lock:
            active = {m["window_id"] for m in self.get_members(team_name)}
        result = {}
        for wid, ids in files.items():
            if wid not in active or Path(wid).name != wid:
                continue
            directory = self._mailbox_dir(team_name, wid)
            result[wid] = [
                mail for mid in ids if mid.startswith("mail_") and Path(mid).name == mid
                and (mail := self._read_json(directory / f"{mid}.json"))
            ]
        return result

    def get_mailbox_mails(self, window_id: str, team_name: str = DEFAULT_TEAM) -> List[Dict[str, Any]]:
        """获取窗口邮箱中的所有邮件（按创建时间排序）"""
        mailbox_dir = self._mailbox_dir(team_name, window_id)
        if not mailbox_dir.exists():
            return []

        mails = []
        for f in mailbox_dir.glob("mail_*.json"):
            mail = self._read_json(f)
            if mail:
                mails.append(mail)
        # 同毫秒产生的邮件编号含随机后缀，按真实创建时间排序。
        mails.sort(key=lambda item: (item.get("created_at", 0), item.get("id", "")))
        return mails

    def get_pending_tasks(self, window_id: str, team_name: str = DEFAULT_TEAM) -> List[Dict[str, Any]]:
        """获取该成员待处理的任务邮件（串行：只取最早的一个 pending）"""
        mails = self.get_mailbox_mails(window_id, team_name)
        for mail in mails:
            if mail.get("type") == "task" and mail.get("status") == "pending":
                if self._is_current_assignment(mail, window_id, team_name):
                    return [mail]
        return []

    def get_running_tasks(self, window_id: str, team_name: str = DEFAULT_TEAM) -> List[Dict[str, Any]]:
        """获取该成员正在运行的任务邮件"""
        mails = self.get_mailbox_mails(window_id, team_name)
        return [
            m for m in mails
            if m.get("type") == "task" and m.get("status") == "running"
            and self._is_current_assignment(m, window_id, team_name)
        ]

    def get_member_task_summary(self, window_id: str, team_name: str = DEFAULT_TEAM) -> dict:
        """返回成员运行/排队数量及优先展示的任务摘要。"""
        pending = None
        running_count = 0
        queued_count = 0
        running_subject = ""
        for mail in self.get_mailbox_mails(window_id, team_name):
            if mail.get("type") != "task" or mail.get("release_event"):
                continue
            if mail.get("status") == "running" and self._is_current_assignment(mail, window_id, team_name):
                running_count += 1
                if not running_subject:
                    running_subject = mail.get("subject", "")
            elif mail.get("status") == "pending" and self._is_current_assignment(mail, window_id, team_name):
                queued_count += 1
                if pending is None:
                    pending = mail
        if running_count:
            status, subject = "running", running_subject
        elif pending is not None:
            status, subject = "pending", pending.get("subject", "")
        else:
            status, subject = self.get_member_runtime_status(window_id, team_name), ""
        return {
            "status": status,
            "subject": subject,
            "running_count": running_count,
            "queued_count": queued_count,
        }

    def get_member_busy_status(self, window_id: str, team_name: str = DEFAULT_TEAM) -> str:
        status = self.get_member_task_summary(window_id, team_name)["status"]
        return "busy" if status in ("running", "pending") else status

    # ── 成员实时工作状态（runtime status，流式输出/思考同步）──

    def set_member_runtime_status(self, window_id: str, status: str, team_name: str = DEFAULT_TEAM):
        """设置成员实时工作状态（busy/idle），写入 team.json members[wid]

        与邮件状态互补：邮件状态反映任务生命周期（pending/running/done），
        runtime 状态反映流式输出/思考/提问等实时状态（由 main_widget
        ._set_ai_state 同步，供 team_manage(action=list) 查询路径可见）。
        非团队成员静默跳过（不落盘）；成员被清理时随 members 一并删除。
        """
        if status not in ("busy", "idle"):
            return
        with self._data_lock:
            data = self._get_team_data(team_name)
            member = (data.get("members") or {}).get(window_id)
            if not member:
                return
            if member.get("runtime_status") == status:
                return
            member["runtime_status"] = status
            # 🛡️ 落盘失败兜底：runtime 状态由 _set_ai_state 在 UI 线程流式回调
            # 中同步，磁盘只读/满等写失败不应抛 OSError 中断流式收尾。
            # 先更新内存态（本行上方已生效），落盘失败仅告警；下次状态
            # 变化会再次尝试落盘（正常路径行为不变）。
            try:
                self._save_team_data(team_name)
            except OSError as e:
                logger.warning(
                    f"[TeamManager] 成员 {window_id} runtime 状态落盘失败 (status={status}, team={team_name}): {e}"
                )

    def get_member_runtime_status(self, window_id: str, team_name: str = DEFAULT_TEAM) -> str:
        """读取成员实时工作状态（无记录/非团队成员返回 'idle'）"""
        with self._data_lock:
            data = self._get_team_data(team_name)
            member = (data.get("members") or {}).get(window_id)
            if not member:
                return "idle"
            return member.get("runtime_status", "idle")

    def mark_mail_running(self, mail_id: str, window_id: str, team_name: str = DEFAULT_TEAM) -> bool:
        """监听器和 worker 都可能读到同一份 pending 快照，只有抢到的消费者可投递。"""
        return self._update_mail_status(mail_id, window_id, "running", team_name)

    def mark_mail_done(self, mail_id: str, window_id: str, result: str, team_name: str = DEFAULT_TEAM):
        self._update_mail_status(mail_id, window_id, "done", team_name, result)

    def mark_mail_pending(self, mail_id: str, window_id: str, team_name: str = DEFAULT_TEAM):
        """将邮件状态回滚为 pending 并清空 result（修复 T23：收尾不误标 done）。

        done 是终态（get_pending_tasks 只取 status=="pending"，:470），流式收尾
        阶段被注入但未被 LLM 实际处理的邮件若被 mark_mail_done 会永久丢失。
        收尾检测到邮件未被响应时调用本方法回滚 pending，由流结束后的
        _check_and_process_pending 重新排队处理。

        🛡️ F5（T4 Bug6）：read-modify-write 持 _data_lock，防止与并发
        mark_mail_done / mark_mail_running 互相覆盖（lost update 导致
        T23 回滚失效、邮件永久丢失）。
        """
        self._update_mail_status(mail_id, window_id, "pending", team_name)

    def _update_mail_status(
        self,
        mail_id: str,
        window_id: str,
        status: str,
        team_name: str = DEFAULT_TEAM,
        result: str = "",
    ) -> bool:
        """更新邮件状态（mark_mail_running/done 共用）。

        🛡️ F5（T4 Bug6）：read-modify-write 持 _data_lock，防止多线程
        （main_widget 主线程 + worker 线程）并发写同一邮件文件互相覆盖。
        """
        with self._data_lock:
            mailbox_dir = self._mailbox_dir(team_name, window_id)
            mail_file = mailbox_dir / f"{mail_id}.json"
            if mail_file.exists():
                mail = self._read_json(mail_file)
                if mail:
                    if status == "running" and (
                        mail.get("status") != "pending" or not self._is_current_assignment(mail, window_id, team_name)
                    ):
                        return False
                    if mail.get("status") != status:
                        mail.setdefault("status_history", []).append({"status": status, "at": time.time()})
                    mail["status"] = status
                    if result or status == "pending":
                        mail["result"] = result
                    self._write_mail(team_name, window_id, mail)
                    if status == "done" and team_name == self.DEFAULT_TEAM and mail.get("origin_session"):
                        self._record_origin_reply(mail, result)
                    return True
            return False
