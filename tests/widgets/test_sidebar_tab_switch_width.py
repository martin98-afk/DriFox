# -*- coding: utf-8 -*-
"""切页保宽恢复 + left 卡片空间不足让位 回归测试

Bug 1（切页宽度污染）：工作台显隐是 per-tab 记忆，切页瞬切时 QSplitter
重分配空间，窗口放不下会把左栏压窄并触发 TabPanel 同步折叠；切回后释放
空间全归对话区，左栏宽度被永久污染（挤压自动展开要求窗口总宽增长 ≥80px，
布局性释放不触发）。修复：切页前记录左栏宽度/折叠态，切页后按「不变」恢复。

Bug 2（卡片挤成竖条）：窗口空间不足时打开 left 卡片，_left_card_frame_target
把 frame 钳到 TabPanel 收起宽附近，卡片区被挤成竖条不可读。修复：打开前
工作台让位（规则 2 同源），仍不足时保卡片最小可用宽。
"""

import pytest

from plugins.qt_frontend.widgets.tab_manager_window import (
    _CHAT_ABSOLUTE_MIN_WIDTH,
    _COLLAPSED_PANEL_WIDTH,
    _EXPANDED_MIN_CONTENT_WIDTH,
    _FRAME_PADDING_X,
    _LEFT_CARD_MIN_VISIBLE_WIDTH,
    _MIN_CHAT_WIDTH,
    TabManagerWindow,
)


class _StubSplitter:
    """最小 QSplitter 替身：只提供 sizes() / setSizes()"""

    def __init__(self, sizes):
        self._sizes = list(sizes)

    def sizes(self):
        return list(self._sizes)

    def count(self):
        return len(self._sizes)

    def setSizes(self, sizes):
        self._sizes = list(sizes)


class _StubPanel:
    """最小 TabPanel 替身：只提供恢复逻辑所需状态"""

    def __init__(self):
        self._collapsed = False
        self._collapsed_by_squeeze = False
        self._animating = False
        self._left_card_present = False
        self._auto_collapse_suppressed = False
        self._collapsed_min_width = _COLLAPSED_PANEL_WIDTH
        self._auto_collapse_width = _EXPANDED_MIN_CONTENT_WIDTH  # 折叠线（content 宽）
        self.sync_calls = 0

    def sync_collapsed_ui(self):
        self.sync_calls += 1

    def set_auto_collapse_suppressed(self, suppressed):
        self._auto_collapse_suppressed = suppressed


class _StubWindow:
    """承载 _restore_tab_frame_after_tab_switch 所需的最小宿主"""

    def __init__(self, sizes):
        self._tab_panel = _StubPanel()
        self._splitter = _StubSplitter(sizes)

    def get_current_window(self):
        return None  # 无活跃窗口：memory 回写/守卫自动跳过

    def _splitter_sizes_with_left(self, left_w):
        """与 TabManagerWindow 真实现同构（含工作台三窗格分支）"""
        sizes = self._splitter.sizes()
        total = sum(sizes)
        if len(sizes) >= 3:
            wb = sizes[2]
            return [left_w, max(0, total - left_w - wb), wb]
        return [left_w, max(0, total - left_w)]


class _StubTargetWindow:
    """_left_card_frame_target 所需最小宿主（sizes 存在时不读 width()）"""

    def __init__(self, sizes):
        self._splitter = _StubSplitter(sizes)


_BASE_FRAME_W = _COLLAPSED_PANEL_WIDTH + _FRAME_PADDING_X  # 60


# ── Bug 1：切页保宽恢复 ──


def test_restore_after_squeeze_rebuilds_width(qapp):
    """切页被工作台挤压（左栏 414→160）：切回后恢复切前宽度"""
    win = _StubWindow([160, 1040, 0])
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, 414, False)
    assert win._splitter.sizes()[0] == 414
    assert win._splitter.sizes()[1] == 786  # 被挤压的宽度从对话区归还
    assert win._tab_panel._collapsed is False


def test_restore_rebuilds_collapsed_state(qapp):
    """切前折叠态、切页中被翻开（挤压链路残留）：还原折叠态与宽度，清挤压标记"""
    win = _StubWindow([160, 1040, 0])
    win._tab_panel._collapsed = True
    win._tab_panel._collapsed_by_squeeze = True
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, _BASE_FRAME_W, True)
    assert win._tab_panel._collapsed is True
    assert win._tab_panel._collapsed_by_squeeze is False  # 挤压标记清除
    assert win._splitter.sizes()[0] == _BASE_FRAME_W
    assert win._tab_panel.sync_calls == 0  # 折叠态一致，UI 形态无需刷新


def test_initial_narrow_snapshot_does_not_collapse_expanded_sidebar(qapp):
    win = _StubWindow([308, 792, 0])
    win._tab_panel._auto_collapse_suppressed = True
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, 95, False)
    assert win._splitter.sizes() == [308, 792, 0]
    assert not win._tab_panel._auto_collapse_suppressed


def test_restore_noop_when_unchanged(qapp):
    """切页未挤压：零操作（不覆盖用户当前宽度）"""
    win = _StubWindow([414, 786, 0])
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, 414, False)
    assert win._splitter.sizes() == [414, 786, 0]
    assert win._tab_panel.sync_calls == 0


def test_restore_runs_when_card_present(qapp):
    """卡片占位期：restore 按外层 frame 总宽恢复（按比例还原内层，不破坏编排）

    用户环境 left 卡片常驻，旧实现一刀切跳过导致切页保宽永不生效。
    """
    win = _StubWindow([160, 1040, 0])
    win._tab_panel._left_card_present = True
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, 414, False)
    assert win._splitter.sizes()[0] == 414


def test_restore_clears_suppression(qapp):
    """切页期折叠抑制必须解除（否则后续用户真实拖窄不再折叠）"""
    win = _StubWindow([414, 786, 0])
    win._tab_panel._auto_collapse_suppressed = True
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, 414, False)
    assert win._tab_panel._auto_collapse_suppressed is False


def test_restore_aborts_when_saved_changed(qapp):
    """切页后 saved 被新编排改写（如用户重新拖拽）：快照过时，恢复放弃

    实测场景（探针 repro_sidebar_tab_width）：切页排队的 restore 撞上
    250ms 动画重试，执行时用户已拖出新宽度并更新 saved——过时的 prev
    会把新意图覆盖掉（记忆 414 被打回 201，此后一切恢复失效）。
    """
    win = _StubWindow([414, 786, 0])
    win._tab_switch_saved_snapshot = ("saved", 201)  # 切页时基准=201
    win._saved_panel_frame_width = 414  # 执行时已被新拖拽改写
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, 201, False)
    assert win._splitter.sizes()[0] == 414  # 新意图不被覆盖


def test_restore_runs_when_snapshot_matches(qapp):
    """基准未变（快照一致）：守卫放行，正常恢复"""
    win = _StubWindow([150, 1050, 0])
    win._tab_switch_saved_snapshot = ("saved", 414)
    win._saved_panel_frame_width = 414
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, 414, False)
    assert win._splitter.sizes()[0] == 414


def test_restore_runs_without_snapshot(qapp):
    """无快照（stub/旧路径）：守卫跳过，行为不变"""
    win = _StubWindow([150, 1050, 0])
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, 414, False)
    assert win._splitter.sizes()[0] == 414


def test_restore_ignores_invalid_prev_width(qapp):
    """prev_left_w<=0（splitter 未就绪）不动作"""
    win = _StubWindow([160, 1040, 0])
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, 0, False)
    assert win._splitter.sizes()[0] == 160


def test_restore_writes_back_saved_width_when_expanded(qapp):
    """展开态恢复后回写 _saved_panel_frame_width（供折叠→展开/挤压恢复复用）"""
    win = _StubWindow([150, 1050, 0])
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, 414, False)
    assert win._saved_panel_frame_width == 414


def test_restore_no_per_tab_writeback(qapp):
    """全局统一宽度：恢复只写全局 saved，不产生 per-tab 记忆

    2026-11-02 语义定案：切页后各页宽度恒定，最后一次拖拽对每页生效，
    不再给目标窗口写 _tab_sidebar_frame_w（属性已从实现中移除）。
    """
    win = _StubWindow([150, 1050, 0])
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, 414, False)
    assert win._saved_panel_frame_width == 414
    assert not hasattr(win, "_tab_sidebar_frame_w")


def test_restore_no_saved_writeback_when_collapsed(qapp):
    """折叠态恢复不写 saved（saved 语义是下次展开的宽度）"""
    win = _StubWindow([150, 1050, 0])
    win._tab_panel._collapsed = True
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, _BASE_FRAME_W, True)
    assert not hasattr(win, "_saved_panel_frame_width")


# ── 切页恢复基准宽（Bug 1 二次修复：即时宽度已被污染的场景）──


def test_baseline_expanded_uses_saved_width(qapp):
    """展开态：即时宽被其他标签页工作台挤压污染（414→150）时，基准取意图宽 414"""
    win = _StubWindow([150, 1050, 0])
    win._saved_panel_frame_width = 414
    assert TabManagerWindow._tab_switch_baseline_width(win, 150, False) == 414


def test_baseline_expanded_falls_back_to_current(qapp):
    """展开态：saved 缺省（从未拖拽）→ 退化为即时宽，行为不变"""
    win = _StubWindow([201, 999, 0])
    assert TabManagerWindow._tab_switch_baseline_width(win, 201, False) == 201


def test_baseline_expanded_current_wider_than_saved(qapp):
    """展开态：即时宽大于 saved（saved 落后）→ 取即时宽"""
    win = _StubWindow([414, 786, 0])
    win._saved_panel_frame_width = 201
    assert TabManagerWindow._tab_switch_baseline_width(win, 414, False) == 414


def test_baseline_collapsed_uses_current_width(qapp):
    """折叠态：基准即即时宽（折叠宽就是意图），不受 saved 影响"""
    win = _StubWindow([60, 1140, 0])
    win._saved_panel_frame_width = 414
    assert TabManagerWindow._tab_switch_baseline_width(win, 60, True) == 60


# ── Bug 3：卡片态切页往返宽度丢失 ──


def test_restore_aborts_when_card_becomes_active(qapp):
    """切页后目标页卡片活跃（态翻转 False→True）：放弃恢复，宽度归卡片编排

    实测场景：A 页开 left 卡片（frame=428）→ 切到无卡 B 页（frame=201）
    → 切回 A。切页排队的 restore 携「B 页无卡宽 201」，执行时卡片编排
    已把 A 恢复到 428（卡片重开）——若放行，201 会覆盖 428，卡片区被
    挤成残条（用户报告「切回后变成没有卡片时的宽度」）。
    """
    win = _StubWindow([201, 1099, 0])
    calls = []

    def _card_active():
        calls.append(1)
        return True  # 执行时卡片已恢复活跃

    win._left_card_area_active = _card_active
    win._tab_switch_card_active_snapshot = False  # 切页时卡片未活跃
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, 201, False)
    assert win._splitter.sizes()[0] == 201, "卡片活跃时不做恢复（宽度归相机编排重落位）"
    assert calls, "守卫必须检查卡片态"


def test_restore_runs_when_card_state_unchanged(qapp):
    """卡片态未变（True→True，卡片常驻切页）：守卫放行，挤压照常还原

    用户环境 left 卡片常驻：切页时卡片态不变，切页挤压仍需 restore 还原。
    守卫不得把常驻场景一刀切拦掉（回归保护）。
    """
    win = _StubWindow([160, 1040, 0])
    win._left_card_area_active = lambda: True
    win._tab_switch_card_active_snapshot = True
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, 414, False)
    assert win._splitter.sizes()[0] == 414


def test_restore_runs_when_card_state_unchanged_inactive(qapp):
    """卡片态未变（False→False，均无卡）：守卫放行，普通切页挤压照常还原"""
    win = _StubWindow([160, 1040, 0])
    win._left_card_area_active = lambda: False
    win._tab_switch_card_active_snapshot = False
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, 414, False)
    assert win._splitter.sizes()[0] == 414


def test_restore_aborts_when_card_becomes_inactive(qapp):
    """切页后卡片从活跃→不活跃（A 卡 → B 无卡）：宽度归卡片关闭编排

    旧行为（已修）：restore 把含卡片槽的 frame 总宽（如 460）灌给无卡页，
    TabPanel 被拉宽 → resizeEvent 自动展开 → 全局折叠态被翻转（横跳源头）。
    新语义：双向翻转都放弃；无卡页宽度由卡片关闭编排落位（其内部已按
    当前活跃页 win_mem 回落，见 _on_left_card_area_toggled else 分支）。
    """
    win = _StubWindow([60, 1036, 0])
    win._tab_panel._collapsed = True
    win._left_card_area_active = lambda: False
    win._tab_switch_card_active_snapshot = True  # 切页时卡片活跃，执行时已关
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, 460, True)  # prev 含卡片槽
    assert win._splitter.sizes()[0] == 60  # 不被拉到 460
    assert win._tab_panel._collapsed is True


def test_restore_runs_without_card_snapshot(qapp):
    """无卡片态快照（stub/旧路径）：守卫跳过，行为不变"""
    win = _StubWindow([160, 1040, 0])
    win._left_card_area_active = lambda: True
    # 不设 _tab_switch_card_active_snapshot
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, 414, False)
    assert win._splitter.sizes()[0] == 414


def test_card_slot_chrome_extra_constant(qapp):
    """卡片槽位→frame 换算补偿常量存在且为正（防回退成 0 引入逐轮递减）

    取值 = sidebarSplitter handle 宽（4）。QSS margin-left 已含在
    _FRAME_PADDING_X 内，不再重复计入（2026-11-18 左栏改贴边后为 4）。
    """
    from plugins.qt_frontend.widgets.tab_manager_window import _CARD_SLOT_CHROME_EXTRA

    assert _CARD_SLOT_CHROME_EXTRA == 4


# ── Bug 2：left 卡片 frame 目标宽 ──


def test_frame_target_full_space_no_clamp(qapp):
    """空间充足：目标 = 收起宽 + 卡片宽，不被钳"""
    win = _StubTargetWindow([60, 1340, 0])
    assert TabManagerWindow._left_card_frame_target(win, 360) == _BASE_FRAME_W + 360


def test_frame_target_with_workbench_enough(qapp):
    """工作台开着且放得下：cap = 总宽 - 工作台 - 聊天区最小宽，卡片满宽"""
    win = _StubTargetWindow([60, 846, 494])  # 总宽 1400，free=906，cap=506 > 420
    assert TabManagerWindow._left_card_frame_target(win, 360) == _BASE_FRAME_W + 360


def test_fullscreen_left_card_uses_same_width_on_chat_and_workbench(qapp):
    """全屏主页面可以随左卡缩放，无需再为第二个页面预留宽度。"""
    for total in (720, 880, 1400):
        for on_chat in (True, False):
            main = total - _BASE_FRAME_W
            sizes = [_BASE_FRAME_W, main, 0] if on_chat else [_BASE_FRAME_W, 0, main]
            win = _StubTargetWindow(sizes)
            win._wb_fullscreen = True
            win._workbench_frame = _StubWBFrame(visible=not on_chat)
            target = TabManagerWindow._left_card_frame_target(win, 360)
            expected = max(_BASE_FRAME_W + _LEFT_CARD_MIN_VISIBLE_WIDTH, total - _MIN_CHAT_WIDTH)
            assert target == min(_BASE_FRAME_W + 360, expected)


def test_frame_target_keeps_card_usable_when_tight(qapp):
    """让位后（wb=0）仍偏窄（总宽 800）：聊天区保 450，卡片区仍可用"""
    win = _StubTargetWindow([60, 740, 0])
    target = TabManagerWindow._left_card_frame_target(win, 360)
    assert target == 800 - _MIN_CHAT_WIDTH
    assert target - _BASE_FRAME_W >= _LEFT_CARD_MIN_VISIBLE_WIDTH


def test_frame_target_chat_absolute_floor(qapp):
    """极端窄窗口（总宽 500）：聊天区压到绝对下限，卡片区仍 > 0（不再竖条）"""
    win = _StubTargetWindow([60, 440, 0])
    target = TabManagerWindow._left_card_frame_target(win, 360)
    # cap = max(60+240, 500-400)=300 → free-300=200 < 300 → 妥协 max(60, 200)=200
    assert target == 200
    assert target > _BASE_FRAME_W  # 卡片区仍 > 0，不再挤成竖条
    # 聊天区不低于绝对下限
    assert 500 - target >= _CHAT_ABSOLUTE_MIN_WIDTH - 1
    assert target - _BASE_FRAME_W < _MIN_CHAT_WIDTH  # 确属妥协路径


# ── Bug 3：挤压折叠右侧工作台后卡片未展开到应有宽度 ──
# 场景：窄窗口开 left 卡片 → 协调收工作台（hide 已调）→ QSplitter sizes()
# 在布局激活前仍报隐藏前旧占位宽 → cap 照抄旧值把卡片钳成窄条，工作台
# 让出的空间全落对话区。修复：工作台不可见即按 0 占宽参与 cap。
class _StubWBFrame:
    """工作台 frame 替身：isVisible 模拟 hide 已调用但布局未刷新的瞬态"""
    def __init__(self, visible):
        self._visible = visible
    def isVisible(self):
        return self._visible


def test_frame_target_ignores_stale_workbench_sizes(qapp):
    """工作台不可见但 sizes 仍报旧占位宽（494）：cap 按 wb=0，卡片满宽"""
    win = _StubTargetWindow([60, 546, 494])  # 总宽 1100，494 为 hide 前旧值
    win._workbench_frame = _StubWBFrame(visible=False)
    # 旧实现：free=606 → cap=300 → target=300（窄条）；修复后 free=1100 → 不钳
    assert TabManagerWindow._left_card_frame_target(win, 360) == _BASE_FRAME_W + 360


def test_frame_target_counts_visible_workbench(qapp):
    """留足聊天区绝对下限时，可见工作台会把卡片钳制到最小可用宽。"""
    win = _StubTargetWindow([_BASE_FRAME_W, 546, 494])
    win._workbench_frame = _StubWBFrame(visible=True)
    assert TabManagerWindow._left_card_frame_target(win, 360) == (
        _BASE_FRAME_W + _LEFT_CARD_MIN_VISIBLE_WIDTH
    )


def test_restore_aborts_when_card_deactivates(qapp):
    """卡片态翻转（开→关）：宽度归卡片编排，restore 不迁移卡片槽总宽

    旧实现只在「目标页卡片活跃」方向放弃；切出卡片页方向放行，把含卡片
    槽的 frame 总宽（460）灌给无卡页 → TabPanel 被拉宽 → resizeEvent 自动
    展开 → 全局折叠态被翻转。
    """
    win = _StubWindow([60, 1036, 0])
    win._tab_panel._collapsed = True
    win._tab_switch_card_active_snapshot = True  # 切页前 A 页卡片活跃
    win._left_card_area_active = lambda: False  # 执行时卡片已投影关闭
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, 460, True)  # prev 含卡片槽
    assert win._splitter.sizes()[0] == 60  # 不被拉到 460
    assert win._tab_panel._collapsed is True


def test_restore_replay_reads_live_cfg(qapp, monkeypatch):
    """启动补射跟随实时 cfg：启动后用户已折叠的，补射不得按启动快照翻回"""

    class _CfgItem:
        value = True

    class _Cfg:
        ui_sidebar_collapsed = _CfgItem

    class _Settings:
        @staticmethod
        def get_instance():
            return _Cfg

    monkeypatch.setattr("plugins.foundation.utils.config.Settings", _Settings)
    win = _StubWindow([201, 999, 0])
    win._tab_panel._collapsed = True  # 用户启动后已手动折叠
    win._left_card_area_active = lambda: False
    TabManagerWindow._apply_restored_panel_width(win)
    assert win._splitter.sizes()[0] == _BASE_FRAME_W  # 落位折叠宽
    assert win._tab_panel._collapsed is True  # 不被翻回展开


def test_restore_keeps_collapsed_when_workbench_blocks_space(qapp):
    """右栏占位、几何放不下展开态：保持折叠与挤压标记，不 setSizes

    回归：切页/新建时 restore 把宽度还原到折叠区，QSplitter 落地后
    TabPanel.resizeEvent 立即折回并启动 200ms 收起动画 → 用户可见
    「左栏先往外弹一下再缩回」。
    """
    win = _StubWindow([60, 540, 300])  # 总宽 900，工作台 300
    win._tab_panel._collapsed = True
    win._tab_panel._collapsed_by_squeeze = True
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, 414, False)
    assert win._splitter.sizes()[0] == 60  # 未展开
    assert win._tab_panel._collapsed is True
    assert win._tab_panel._collapsed_by_squeeze is True  # 空间恢复后仍需自动展开
    assert win._tab_panel.sync_calls == 0

def test_restore_aborts_stale_startup_snapshot(qapp):
    """启动期快照作废：快照拍在启动恢复折叠之前，迟到执行不得翻回展开

    实测启动日志：「restore 执行 prev=191 collapsed=False 50->191」——
    折叠已按存档恢复（50），切页保宽携默认展开态快照把它翻回 191。
    """
    win = _StubWindow([60, 1040, 0])
    win._tab_panel._collapsed = True  # 启动恢复已落位折叠
    win._startup_sidebar_target = True  # 存档要求折叠
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, 191, False)
    assert win._splitter.sizes()[0] == 60  # 不被拉到展开宽
    assert win._tab_panel._collapsed is True

def test_restore_not_blocked_after_user_expand(qapp):
    """守卫不误拦运行期：当前态已偏离启动目标（用户手动展开）时照常恢复"""
    win = _StubWindow([160, 1040, 0])
    win._tab_panel._collapsed = False
    win._startup_sidebar_target = True  # 启动时存档是折叠，用户已手动展开
    TabManagerWindow._restore_tab_frame_after_tab_switch(win, 414, False)
    assert win._splitter.sizes()[0] == 414
