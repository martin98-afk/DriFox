# -*- coding: utf-8 -*-
"""流式高度通道噪声守卫回归测试（B1 回缩修复）。

症状（2026-10-09 用户报告）：
1. 流式输出中大模型卡片「生长中回缩」——高度偶尔缩一下再长回去。
2. 消息列表卡片「高度跳变」——静态卡片底边忽高忽低。

根因：save/restore、reorganizeContent 等 DOM 事务存在跨帧 scrollHeight 塌缩
窗口（P052 自证），塌缩读数穿透 rAF 合并 + 80ms 防抖后：
- 追踪活跃时 target 被直接改小（无方向守卫）→ tick 朝小值滑 → 肉眼回缩；
- 非追踪流式路径下调 >=40px 立即应用 → 先缩后涨；
- 非流式路径对 ±2px 测量噪声双向立即 snap → 静态振荡。

修复：追踪中上调 retarget / 下调挂起 500ms；流式收拢统一挂起；非流式 2px 死区。
"""

import os
import sys
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.message_card import MessageCard


class _StubViewer:
    """最小 viewer 桩：高度可控，记录 setFixedHeight 调用。"""

    def __init__(self, height=40):
        self._height = height
        self.set_calls = []

    @property
    def height(self):
        return lambda: self._height

    @property
    def minimumHeight(self):
        return lambda: self._height

    def setFixedHeight(self, h):
        self.set_calls.append(h)
        self._height = h


class _PreviewViewer(_StubViewer):
    """带显隐/刷新接口的 viewer 桩（resize preview 退出路径用）。"""

    def __init__(self, height=40):
        super().__init__(height)
        self.visible = True

    def hide(self):
        self.visible = False

    def show(self):
        self.visible = True

    def setUpdatesEnabled(self, _enabled):
        pass

    def update(self):
        pass

    def update_height(self):
        pass

    def restore_content_fade(self):
        pass


def _make_streaming_card(qapp, viewer_height=500):
    """构造一张流式态 assistant 卡 + 可控高度 viewer 桩。"""
    container = QWidget()
    card = MessageCard(role="assistant", model_name="test-model")
    card.setParent(container)
    card.viewer = _StubViewer(viewer_height)
    card._streaming = True
    container.show()
    qapp.processEvents()
    return container, card


class TestTrackDirectionGuard:
    """追踪活跃时上报的方向守卫。"""

    def test_growth_retargets_and_cancels_pending(self, qapp):
        container, card = _make_streaming_card(qapp)
        try:
            card._target_viewer_height = 600
            card._stream_height_anim_active = True
            card._pending_shrink_height = 550  # 预置一笔挂起收缩
            card._update_height(700)
            assert card._target_viewer_height == 700
            # 上调 = 内容填平收拢需求 → 取消挂起
            assert card._pending_shrink_height is None
            # viewer 未被直接改写（交给 tick）
            assert card.viewer.set_calls == []
        finally:
            container.deleteLater()
            qapp.processEvents()

    def test_shrink_suspends_not_retargets(self, qapp):
        container, card = _make_streaming_card(qapp)
        try:
            card._target_viewer_height = 600
            card._stream_height_anim_active = True
            # 塌缩噪声：600 → 300（大步下调）
            card._update_height(300)
            # target 不被实时改小（tick 继续朝旧目标走）
            assert card._target_viewer_height == 600
            # 进入 500ms 稳定窗挂起，等待恢复上报或落地
            assert card._pending_shrink_height == 300
            assert card.viewer.set_calls == []
        finally:
            container.deleteLater()
            qapp.processEvents()

    def test_duplicate_report_ignored(self, qapp):
        container, card = _make_streaming_card(qapp)
        try:
            card._target_viewer_height = 600
            card._stream_height_anim_active = True
            card._update_height(600)
            assert card._target_viewer_height == 600
            assert card._pending_shrink_height is None
        finally:
            container.deleteLater()
            qapp.processEvents()

    def test_equal_report_cancels_pending(self, qapp):
        """等值上报 = 内容意愿未变：必须取消挂起的塌缩读数，否则 500ms 后错误落地。"""
        container, card = _make_streaming_card(qapp)
        try:
            card._target_viewer_height = 600
            card._stream_height_anim_active = True
            card._pending_shrink_height = 400  # 此前一笔塌缩挂起
            card._update_height(600)  # 恢复上报 == 意愿值
            assert card._target_viewer_height == 600
            assert card._pending_shrink_height is None
        finally:
            container.deleteLater()
            qapp.processEvents()

    def test_finish_track_follows_shrink_report(self, qapp):
        """FINISH 结束态追踪（_streaming=False）：上报是折叠动画真实收敛值，必须实时跟随。

        回归背景：守卫若覆盖结束态，折叠后的收拢上报被挂起，而
        _apply_pending_shrink 因 _streaming=False 丢弃 → tick 收敛在旧
        target → 流式结束后卡片底部大片空白（2026-10-09 真机截图）。
        """
        container, card = _make_streaming_card(qapp, viewer_height=1300)
        try:
            card._streaming = False
            card._target_viewer_height = 1300
            card._stream_height_anim_active = True
            card._update_height(1100)  # 折叠动画完成后的真实值
            assert card._target_viewer_height == 1100
            assert card._pending_shrink_height is None
        finally:
            container.deleteLater()
            qapp.processEvents()

    def test_height_tick_defers_during_scroll_and_resumes(self, qapp, monkeypatch):
        """滚动期不重复提交高度，滚动停止后仍从最新目标继续收敛。"""
        container, card = _make_streaming_card(qapp, viewer_height=500)
        try:
            card._target_viewer_height = 700
            card._stream_height_anim_active = True
            scroll_active = True
            monkeypatch.setattr(
                "plugins.qt_frontend.widgets.message_card.is_scroll_active",
                lambda: scroll_active,
            )

            card._stream_height_tick_step()

            assert card.viewer.set_calls == []
            assert card._stream_height_anim_active is True
            assert card._target_viewer_height == 700

            scroll_active = False
            card._stream_height_tick_step()

            assert card.viewer.set_calls
            assert card.viewer.set_calls[-1] > 500
        finally:
            container.deleteLater()
            qapp.processEvents()


class TestStreamingShrinkSuspends:
    """非追踪流式路径：收拢（含 >=40px 大步）统一挂起。"""

    def test_large_shrink_suspends(self, qapp):
        container, card = _make_streaming_card(qapp, viewer_height=500)
        try:
            card._update_height(300)  # -200px 大步下调
            # 防抖 80ms timer 启动，值暂存
            assert card._debounced_target_height == 300
            card._apply_debounced_height()
            # 不立即应用：进挂起稳定窗
            assert card._pending_shrink_height == 300
            assert card.viewer.set_calls == []
        finally:
            container.deleteLater()
            qapp.processEvents()

    def test_growth_cancels_pending_shrink(self, qapp):
        container, card = _make_streaming_card(qapp, viewer_height=500)
        try:
            card._update_height(400)
            card._apply_debounced_height()
            assert card._pending_shrink_height == 400
            # 正文增长填平收拢需求
            card._update_height(560)
            card._apply_debounced_height()
            assert card._pending_shrink_height is None
        finally:
            container.deleteLater()
            qapp.processEvents()

    def test_pending_shrink_lands_when_quiet(self, qapp):
        container, card = _make_streaming_card(qapp, viewer_height=500)
        try:
            card._update_height(300)
            card._apply_debounced_height()
            assert card._pending_shrink_height == 300
            # 500ms 稳定窗到期（工具框折叠确认稳定），手动触发落地
            card._apply_pending_shrink()
            # 落地收拢：追踪或 snap，viewer 高度朝 300 收敛
            assert card.viewer.set_calls or card._stream_height_anim_active
        finally:
            container.deleteLater()
            qapp.processEvents()

    def test_abnormal_collapse_to_min_height_is_dropped(self, qapp):
        """目标 <=120px 且比当前矮 200px 以上 = DOM 重建中间态，不得落地。

        回归低配机「对话中的卡片突然缩成一条又长回来」：WebEngine 渲染慢，
        中间态撑满 500ms 稳定窗且期间没有新的真实上报来取消挂起，落地即闪灭。
        """
        container, card = _make_streaming_card(qapp, viewer_height=500)
        try:
            card._pending_shrink_height = 40
            card._apply_pending_shrink()
            assert card.viewer.set_calls == [], "异常塌缩不得写入 viewer 高度"
            assert card._pending_shrink_height is None, "挂起项必须清空，不能反复重试"
        finally:
            container.deleteLater()
            qapp.processEvents()


class TestResizePreviewCollapseGuard:
    """resize preview 退出：中间态塌缩读数不得当作真实高度落地。"""

    def test_preview_exit_ignores_abnormal_collapse(self, qapp):
        """pending=40 而 preview 前高度 800 → 不得落 40（卡片会缩成一条）。"""
        container, card = _make_streaming_card(qapp, viewer_height=800)
        try:
            card.viewer = _PreviewViewer(800)
            card._resize_preview_mode = True
            card._pending_viewer_height = 40
            card.set_resize_preview_mode(False)
            assert card.viewer.height() == 800, "异常塌缩读数不得写入 viewer"
        finally:
            container.deleteLater()
            qapp.processEvents()


    def test_preview_exit_applies_confirmed_fold(self, qapp):
        container, card = _make_streaming_card(qapp, viewer_height=800)
        try:
            card.viewer = _PreviewViewer(800)
            card._resize_preview_mode = True
            card._pending_viewer_height = 78
            card.viewer._confirmed_toggle_height = 78
            card.set_resize_preview_mode(False)
            assert card.viewer.height() == 78
        finally:
            container.deleteLater()
            qapp.processEvents()


class TestNonStreamCollapseGuard:
    """非流式高度通道：单拍异常塌缩读数不得直接落地。"""

    def test_single_collapse_report_is_dropped(self, qapp):
        """800 → 40：首次上报判为中间态，viewer 不动。"""
        container, card = _make_streaming_card(qapp, viewer_height=800)
        try:
            card._streaming = False
            card._last_applied_viewer_height = 800
            card._update_height(40)
            assert card.viewer.height() == 800
        finally:
            container.deleteLater()
            qapp.processEvents()

    def test_repeated_collapse_report_extends_confirm(self, qapp):
        """同值重复只续期复核，不立即落地（中间态常跨多帧且读数相近）。"""
        container, card = _make_streaming_card(qapp, viewer_height=800)
        try:
            card._streaming = False
            card._last_applied_viewer_height = 800
            card._update_height(40)
            card._update_height(40)
            assert card.viewer.height() == 800, "重复读数不是真实变短的可靠证据"
            card._land_collapsed_report()  # 第一阶段：复测，不落地
            assert card.viewer.height() == 800
            card._land_collapsed_report()  # 第二阶段：落地
            assert card.viewer.height() == 40, "复核确认后必须落地，不得锁死"
        finally:
            container.deleteLater()
            qapp.processEvents()

    def test_collapse_guard_does_not_pollute_height_cache(self, qapp):
        """被丢弃的 40px 不得写入宽度→高度缓存（resize 预测会复原成一条）。"""
        container, card = _make_streaming_card(qapp, viewer_height=800)
        try:
            card._streaming = False
            card._last_applied_viewer_height = 800
            card._last_synced_width = 800
            card._update_height(40)
            assert 40 not in card._height_cache.values(), "中间态高度不得进缓存"
        finally:
            container.deleteLater()
            qapp.processEvents()

    def test_partial_collapse_not_cached(self, qapp):
        """缝隙区间的中间态（300px，未被异常守卫拦截）同样不得进缓存。"""
        container, card = _make_streaming_card(qapp, viewer_height=800)
        try:
            card._streaming = False
            card._last_applied_viewer_height = 800
            card._last_synced_width = 800
            card._update_height(300)
            assert 300 not in card._height_cache.values(), "中间态高度不得进缓存"
        finally:
            container.deleteLater()
            qapp.processEvents()

    def test_equal_report_writes_height_cache(self, qapp):
        """等值回传 = 高度已稳定：必须写入缓存，供 resize 预测使用。"""
        container, card = _make_streaming_card(qapp, viewer_height=800)
        try:
            card._streaming = False
            card._last_applied_viewer_height = 800
            card._last_synced_width = 800
            card._update_height(800)
            assert card._height_cache.get(800) == 800
        finally:
            container.deleteLater()
            qapp.processEvents()

    def test_confirm_renewal_has_absolute_cap(self, qapp):
        """同值持续上报不能无限续期：超过绝对上限必须强制结算。"""
        import time as _time

        container, card = _make_streaming_card(qapp, viewer_height=800)
        try:
            card._streaming = False
            card._last_applied_viewer_height = 800
            card._update_height(40)
            card.__dict__["_collapse_first_at"] = _time.monotonic() - 1.0
            card._update_height(40)
            assert card.viewer.height() == 40, "超过续期上限必须落地"
        finally:
            container.deleteLater()
            qapp.processEvents()

    def test_land_stops_height_anim(self, qapp):
        """复核落地前必须停掉 FINISH 缓动，否则下一帧会被弹回旧高度。"""
        from PyQt5.QtCore import QAbstractAnimation

        container, card = _make_streaming_card(qapp, viewer_height=800)
        try:
            card._streaming = False
            card._last_applied_viewer_height = 800
            card._update_height(40)
            card.__dict__["_collapse_rechecked"] = True  # 跳过复测阶段
            card._height_anim = MagicMock()
            card._height_anim.state.return_value = QAbstractAnimation.Running
            card._land_collapsed_report()
            card._height_anim.stop.assert_called_once()
        finally:
            container.deleteLater()
            qapp.processEvents()

    def test_finish_track_rejects_abnormal_collapse(self, qapp):
        """FINISH 结束态追踪：异常塌缩不得改写 target（tick 会缩成一条）。"""
        container, card = _make_streaming_card(qapp, viewer_height=800)
        try:
            card._streaming = False
            card._stream_height_anim_active = True
            card._target_viewer_height = 800
            card._update_height(40)
            assert card._target_viewer_height == 800, "中间态不得改追踪目标"
            assert card._collapsed_report_height == 40, "必须转入复核通道"
        finally:
            container.deleteLater()
            qapp.processEvents()

    def test_streaming_real_shrink_goes_through_confirm(self, qapp):
        """流式中真实收缩（工具区折叠）不得被直接丢弃，复核后要能落地。"""
        container, card = _make_streaming_card(qapp, viewer_height=800)
        try:
            card._streaming = True
            card._last_applied_viewer_height = 800
            card._pending_shrink_height = 40
            card._apply_pending_shrink()
            assert card.viewer.height() == 800, "首次不进 viewer"
            assert card._collapsed_report_height == 40, "必须转入复核通道"
            card.__dict__["_collapse_rechecked"] = True
            card._land_collapsed_report()
            assert card.viewer.height() == 40, "真实收缩复核后必须落地"
        finally:
            container.deleteLater()
            qapp.processEvents()

    def test_confirm_timer_fires_and_lands(self, qapp, qtbot):
        """真实复核定时器：300ms 复测 + 150ms 确认后落地（接线完整）。"""
        container, card = _make_streaming_card(qapp, viewer_height=800)
        try:
            card._streaming = False
            card._last_applied_viewer_height = 800
            card._update_height(40)
            qtbot.waitUntil(lambda: card.viewer.height() == 40)
            card._update_height(45)
            assert card.viewer.height() == 45
        finally:
            container.deleteLater()
            qapp.processEvents()

    def test_collapse_lands_after_confirm_timeout(self, qapp):
        """拦截后若始终没有恢复上报，复核确认后必须落地（不得永久留白）。"""
        container, card = _make_streaming_card(qapp, viewer_height=800)
        try:
            card._streaming = False
            card._last_applied_viewer_height = 800
            card._update_height(40)
            card._land_collapsed_report()  # 复测阶段
            card._land_collapsed_report()  # 确认阶段
            assert card.viewer.height() == 40
        finally:
            container.deleteLater()
            qapp.processEvents()

    def test_recovery_report_cancels_confirm(self, qapp):
        """拦截后真实高度恢复上报 → 复核不得再落旧塌缩值。"""
        container, card = _make_streaming_card(qapp, viewer_height=800)
        try:
            card._streaming = False
            card._last_applied_viewer_height = 800
            card._update_height(40)
            card._update_height(800)
            card._land_collapsed_report()
            assert card.viewer.height() == 800
        finally:
            container.deleteLater()
            qapp.processEvents()

    def test_confirm_does_not_land_after_stream_restart(self, qapp):
        """复核窗内卡片重新进入流式：旧塌缩读数不得落地（否则闪灭一下）。"""
        container, card = _make_streaming_card(qapp, viewer_height=800)
        try:
            card._streaming = False
            card._last_applied_viewer_height = 800
            card._update_height(40)
            card._streaming = True
            card._land_collapsed_report()
            assert card.viewer.height() == 800
            card._update_height(900)
            card._arm_collapse_confirm(40)
            assert card._collapsed_report_height == 40
        finally:
            container.deleteLater()
            qapp.processEvents()


class TestNonStreamDeadzone:
    """非流式 ±2px 测量噪声死区。"""

    def test_deadzone_absorbs_noise(self, qapp):
        container, card = _make_streaming_card(qapp, viewer_height=500)
        try:
            card._streaming = False
            card._last_applied_viewer_height = 500
            # ±2px 噪声：viewer 高度不被改写
            card._update_height(502)
            assert card.viewer.height() == 500
            card._update_height(498)
            assert card.viewer.height() == 500
            # ≥3px 真实变化仍走原路径（<10px 立即 snap）
            card._update_height(505)
            assert card.viewer.height() == 505
        finally:
            container.deleteLater()
            qapp.processEvents()
