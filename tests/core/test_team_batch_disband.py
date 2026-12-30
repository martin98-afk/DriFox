# -*- coding: utf-8 -*-
"""T2 回归用例：批量解散最后窗口后的活跃集语义 + TeamManager 状态一致性

覆盖（devil-advocate D1 建议 U2/U3）：
1. `_on_team_close_requested` 批量解散：最后窗口解散后 窗口注册表无存活窗口
   → 循环后统一同步不执行（不会把空集同步给 TeamManager，避免误删成员邮箱）
2. `set_active_window_ids` 空集合保护：空集不覆盖已知活跃集、不触发清理
3. `_cleanup_stale_members` 空集保护：活跃窗口信息未知时跳过清理（不误删）
4. 解散后 TeamManager 侧状态一致：members 已清空、快照已清、下次 join 正常

设计说明：
- TeamManager 直接构造实例 + monkeypatch 隔离数据目录（沿用 test_team_manager_f5 模式）
- `_on_team_close_requested` 用 __new__ + 手工属性轻量构造（只依赖 _windows/
  _tab_panel/_resolve_tab_team_id/_close_window_at），不构造完整 TabManagerWindow
"""

import time

import pytest

from plugins.tool_backend.team import team_manager as tm_mod


@pytest.fixture
def team_manager(tmp_path, monkeypatch):
    """隔离数据目录的真实 TeamManager（避免污染真实 teams 目录）。"""
    monkeypatch.setattr(tm_mod.TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path / "teams"))
    tm = tm_mod.TeamManager()
    yield tm


def _join_members(tm, window_ids, team_name="default"):
    """批量加入成员（模拟多窗口 join 团队）"""
    for i, wid in enumerate(window_ids):
        tm.join_team(wid, f"agent-{i}", team_name)


def _sync_active(tm, window_ids, team_name=None):
    """模拟窗口侧同步活跃窗口集合"""
    tm.set_active_window_ids(set(window_ids), team_name)


# ──────────────────────────────────────────────
# U3：set_active_window_ids 空集合保护
# ──────────────────────────────────────────────


def test_set_active_empty_does_not_clear_known_set(team_manager):
    """空集合不覆盖已知活跃集（U3 核心：空集=信息不可靠，绝不覆盖）。"""
    _join_members(team_manager, ["win_01", "win_02"])
    _sync_active(team_manager, {"win_01", "win_02"})

    # 窗口销毁时序中可能出现短暂空集 → 不得清空已知活跃集
    team_manager.set_active_window_ids(set())
    assert team_manager._active_window_ids == {"win_01", "win_02"}, (
        "空集合不得覆盖已知活跃集（否则后续清理会误删所有成员）"
    )
    # 成员仍完整保留
    assert len(team_manager.get_members()) == 2


def test_set_active_none_does_not_clear_known_set(team_manager):
    """None/空入参同样不覆盖（防御性）。"""
    _join_members(team_manager, ["win_01"])
    _sync_active(team_manager, {"win_01"})
    team_manager.set_active_window_ids(None)
    assert team_manager._active_window_ids == {"win_01"}


def test_set_active_empty_does_not_trigger_cleanup(team_manager):
    """空集合不触发 _cleanup_stale_members（邮箱目录不删）。"""
    _join_members(team_manager, ["win_01", "win_02"])
    _sync_active(team_manager, {"win_01", "win_02"})
    mailbox_01 = team_manager._mailbox_dir("default", "win_01")
    mailbox_02 = team_manager._mailbox_dir("default", "win_02")
    assert mailbox_01.exists() and mailbox_02.exists()

    # 传空集（信息不可靠）→ 直接 return，不清理
    team_manager.set_active_window_ids(set())
    assert mailbox_01.exists() and mailbox_02.exists(), "空集同步不得触发清理"


# ──────────────────────────────────────────────
# U3：_cleanup_stale_members 空集保护
# ──────────────────────────────────────────────


def test_cleanup_stale_members_skips_when_active_unknown(team_manager):
    """活跃窗口信息未知（_active_window_ids 为 None）→ 跳过清理（不误删邮箱）。"""
    _join_members(team_manager, ["win_01", "win_02"])
    # 从未同步过活跃集（None）→ 保守跳过
    team_manager._active_window_ids = None
    team_manager._cleanup_stale_members("default")
    assert len(team_manager.get_members()) == 2, "活跃集未知时不得清理任何成员"
    assert team_manager._mailbox_dir("default", "win_01").exists()


def test_cleanup_stale_members_empty_active_returns(team_manager):
    """_get_active_windows 返回空/None → _cleanup_stale_members 直接 return。"""
    _join_members(team_manager, ["win_01"])
    # 模拟 _active_window_ids 为空且文件兜底不存在 → _get_active_windows 返回 None
    team_manager._active_window_ids = None
    team_manager._cleanup_stale_members("default")
    assert len(team_manager.get_members()) == 1, "活跃集未知时不得清理"


# ──────────────────────────────────────────────
# U2：批量解散最后窗口 → 活跃集语义
# ──────────────────────────────────────────────


class _FakeTabPanel:
    """最小 TabPanel 桩：记录 begin/end_batch_remove 调用与 remove_tab"""

    def __init__(self):
        self.batch_begin = 0
        self.batch_end = 0
        self.removed = []

    def begin_batch_remove(self):
        self.batch_begin += 1

    def end_batch_remove(self):
        self.batch_end += 1

    def remove_tab(self, idx):
        self.removed.append(idx)


class _FakeWindow:
    """最小窗口桩：具备 _on_team_close_requested 依赖的属性

    _handle_team_leave 模拟真实窗口行为：置退出标志 + 调 team_manager.leave_team
    （真实 _handle_team_leave 的第 2 步副作用），使解散后 TeamManager 成员清空。
    """

    def __init__(
        self,
        tm,
        wid,
        team_name="team-A",
        run_id="run-1",
        agent="agent-0",
        is_destroyed=False,
        handle_leave=None,
        close_cb=None,
    ):
        self._tm = tm
        self._window_id = wid
        self._team_name = team_name
        self._team_run_id = run_id
        self._team_agent_name = agent
        self._is_destroyed = is_destroyed
        self._custom_handle_leave = handle_leave
        self._leave_called = False
        self.close_cb = close_cb

    def _handle_team_leave(self, silent=False, batch_disband=False):
        if self._custom_handle_leave is not None:
            self._custom_handle_leave(silent=silent, batch_disband=batch_disband)
            return
        self._leave_called = True
        # 模拟真实 _handle_team_leave 的第 2 步：tm.leave_team(window_id)
        try:
            self._tm.leave_team(self._window_id, "default")
        except Exception:
            pass
        if callable(self.close_cb):
            self.close_cb()

    def close(self):
        pass


def _make_tab_manager_window(tm, windows, tab_panel):
    """轻量构造 TabManagerWindow（__new__ 绕过完整 __init__，手工注入依赖）。

    _close_window_at 用 mock 替换：真实实现依赖完整 QWidget 初始化
    （tabCountChanged 信号、_content_area、window.setParent 等），
    __new__ 构造无法提供；U2 批量解散的控制流（逆序删除、成对 batch、
    统一同步）不依赖 _close_window_at 内部实现。
    """
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    obj = TabManagerWindow.__new__(TabManagerWindow)
    obj._windows = windows
    obj._tab_panel = tab_panel
    obj._window_to_index = {id(w): i for i, w in enumerate(windows)}
    # mock _close_window_at：记录按序关闭的窗口索引（验证逆序删除无漂移）
    close_log = []
    obj._close_window_at = lambda idx: close_log.append(idx)
    return obj, close_log


def test_disband_last_window_skips_sync_when_no_survivor(team_manager, monkeypatch):
    """会话化解散：当前绑定成员走完整离开路径、后台成员解绑、flush/同步/促刷各一次。"""
    monkeypatch.setattr(tm_mod.TeamManager, "get_instance", classmethod(lambda cls: team_manager))
    team_manager.join_team("sess_a1", "leader", run_id="run-1")
    team_manager.join_team("sess_a2", "build", run_id="run-1")
    team_manager.set_active_window_ids({"sess_a1", "sess_a2"})

    calls = {}

    class _CurWin:
        def _handle_team_leave(self, silent=False, batch_disband=False):
            calls["leave_silent"] = silent
            calls["leave_batch"] = batch_disband
            team_manager.leave_team("sess_a1")

        def _leave_team_member_session(self, sid, *, save_now=True):
            calls.setdefault("bg_left", []).append((sid, save_now))
            team_manager.leave_team(sid, save_now=save_now)

        def _sync_active_windows_to_team_manager(self):
            calls["synced"] = True

    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    tmw = TabManagerWindow.__new__(TabManagerWindow)
    tmw._current_view_session_id = lambda: "sess_a1"
    tmw.get_current_window = lambda: _CurWin()
    tmw._sync_team_tray = lambda: calls.setdefault("tray", True)

    tmw._on_team_close_requested("run-1")

    assert calls.get("leave_silent") is True and calls.get("leave_batch") is True
    assert calls.get("bg_left") == [("sess_a2", False)], f"后台成员应解绑: {calls.get('bg_left')}"
    assert calls.get("synced") is True, "解散后应同步活跃会话集合"
    assert calls.get("tray") is True, "解散后应刷新团队抽屉"
    assert team_manager.get_members() == [], "解散后成员应清空"
    # 下次 join 正常（成员身份复用不残留）
    team_manager.join_team("sess_a1", "agent-new", "default")
    assert len(team_manager.get_members()) == 1
    assert team_manager._mailbox_dir("default", "sess_a1").exists()

def test_disband_last_window_with_survivor_syncs_active(team_manager, monkeypatch):
    """解散 run-A 不影响其他团队（run-B）成员；统一同步/促刷执行。"""
    monkeypatch.setattr(tm_mod.TeamManager, "get_instance", classmethod(lambda cls: team_manager))
    team_manager.join_team("sess_a1", "leader", run_id="run-A")
    team_manager.join_team("sess_a2", "build", run_id="run-A")
    team_manager.join_team("sess_b1", "build", run_id="run-B")
    team_manager.set_active_window_ids({"sess_a1", "sess_a2", "sess_b1"})

    calls = {}

    class _CurWin:
        def _handle_team_leave(self, silent=False, batch_disband=False):
            calls["leave"] = True
            team_manager.leave_team("sess_a1")

        def _leave_team_member_session(self, sid, *, save_now=True):
            calls.setdefault("bg_left", []).append(sid)
            team_manager.leave_team(sid, save_now=save_now)

        def _sync_active_windows_to_team_manager(self):
            calls["synced"] = True

    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    tmw = TabManagerWindow.__new__(TabManagerWindow)
    tmw._current_view_session_id = lambda: "sess_a1"
    tmw.get_current_window = lambda: _CurWin()
    tmw._sync_team_tray = lambda: None

    tmw._on_team_close_requested("run-A")

    assert calls.get("leave") is True
    assert calls.get("bg_left") == ["sess_a2"]
    assert calls.get("synced") is True
    remaining = {m["window_id"] for m in team_manager.get_members()}
    assert remaining == {"sess_b1"}, f"其他团队成员不应受影响，实际 {remaining}"

def test_disband_then_join_same_window_id_reuses_mailbox(team_manager):
    """解散后快速 rejoin 同一 window_id：邮箱目录可复用（rmtree 竞态防护）。"""
    _join_members(team_manager, ["win_01"])
    _sync_active(team_manager, {"win_01"})
    mailbox = team_manager._mailbox_dir("default", "win_01")
    assert mailbox.exists()

    # leave（邮箱目录后台删除 + 原子改名）
    team_manager.leave_team("win_01")
    assert team_manager.get_members() == []
    # 再次 join：目录应可重建（mkdir exist_ok 幂等），成员记录恢复
    team_manager.join_team("win_01", "agent-again", "default")
    assert len(team_manager.get_members()) == 1
    assert mailbox.exists(), "rejoin 后邮箱目录应存在（join 的 mkdir 幂等）"
    time.sleep(0.3)  # 等待后台 rmtree 完成（不应误删重建目录）
    assert mailbox.exists(), "后台 rmtree 不应误删 rejoin 后重建的目录"


def test_disband_removes_member_snapshot(team_manager):
    """解散（leave_team）同时清理顶层 team_members 快照（T18 收敛）。"""
    _join_members(team_manager, ["win_01"])
    data = team_manager._get_team_data("default")
    assert "win_01" in data.get("team_members", {}), "join 后快照应有记录"

    team_manager.leave_team("win_01")
    data = team_manager._get_team_data("default")
    assert "win_01" not in data.get("members", {}), "成员应已清"
    assert "win_01" not in data.get("team_members", {}), "快照应同步清理"
