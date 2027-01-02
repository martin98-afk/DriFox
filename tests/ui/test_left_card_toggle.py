# -*- coding: utf-8 -*-
"""回归：左侧 UI 插件开合、窗口最大化/还原时，聊天正文不得被换成占位框。

开合过程中逐帧检查正文视图、占位框与重绘状态。

覆盖：
- open / close：左侧插件卡片展开/收起全程，聊天正文保持可读；
- slide：开合走逐帧过渡（不是一帧瞬切），且 TabPanel 槽宽不被临时拉宽；
- maximize / restore：窗口状态切换全程 `_resize_preview_active` 保持 False。
"""
import pytest

from tests.ui._chat_pixels import count_body_pixels
from PyQt5.QtWidgets import QApplication, QWidget


class _DockCard(QWidget):
    """用于验证左侧卡片布局的最小停靠控件。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(42, True)  # Qt.WA_StyledBackground，QSS 背景才绘制
        self.setStyleSheet("background:#2a2a2a;")
        self.setMinimumWidth(120)


def _make_chat_card(tm, mw, qtbot):
    from plugins.qt_frontend.widgets.message_card import MessageCard
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    # 共享窗口可能还在跟随上一条长回复的底部，导致新插入顶部的取样卡整张处于屏外。
    _reset_to_empty_session(mw)
    tm.resize(1400, 760)
    qtbot.wait(400)
    card = MessageCard(role="assistant")
    qtbot.addWidget(card)
    mw.chat_layout.insertWidget(0, card)
    card.set_content("\n\n".join(["<span style='color:#f00883'>█████████████████████████████████</span>"] * 6))
    card.ensure_rendered()
    qtbot.waitUntil(lambda: card.viewer._is_js_ready and card.viewer.isVisible(), timeout=30000)
    mw.chat_scroll_area.verticalScrollBar().setValue(0)
    mw._do_debounced_resize()
    qtbot.wait(400)
    return card


def _toggle_left_card(tm, card_id, open_it):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    reg = UIPluginRegistry.get_instance()
    if open_it:
        reg.register_floating_card("t-left-toggle", card_id, _DockCard, "left", title="左侧插件")
    reg.toggle_floating_card(card_id)


@pytest.mark.ui
@pytest.mark.parametrize("opening", [True, False])
def test_left_card_toggle_keeps_chat_text(ui_app, qtbot, opening, request):
    """插件开/关全程聊天正文保持可见：不得切占位框、不得整片闪空。"""
    tm, mw = ui_app["tm"], ui_app["chat_window"]
    card = _make_chat_card(tm, mw, qtbot)
    card_id = "t-left-toggle-open" if opening else "t-left-toggle-close"
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    request.addfinalizer(lambda: UIPluginRegistry.get_instance().unload_plugin("t-left-toggle"))
    if not opening:
        _toggle_left_card(tm, card_id, True)
        qtbot.wait(600)
    pixel_counts = []
    frames = []
    try:
        qtbot.waitUntil(lambda: count_body_pixels(card) > 20, timeout=5000)
        before = count_body_pixels(card)
        _toggle_left_card(tm, card_id, opening)
        for _ in range(28):
            qtbot.wait(8)
            pixel_counts.append(count_body_pixels(card))
            frames.append(
                (
                    card.viewer.isVisible(),
                    not card.resize_placeholder.isVisible(),
                    tm._content_area.updatesEnabled(),
                )
            )
    finally:
        from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

        UIPluginRegistry.get_instance().hide_floating_card_globally(card_id)
        qtbot.wait(400)
        mw.chat_layout.removeWidget(card)
        card.hide()
        card.deleteLater()
    assert min(pixel_counts) > before * 0.12, f"正文像素基线={before}，逐帧={pixel_counts}"
    assert all(visible and no_placeholder and updates for visible, no_placeholder, updates in frames), (
        f"opening={opening}: 对话区绘制中断：{frames}"
    )


@pytest.mark.ui
@pytest.mark.parametrize("motion", [True, False])
def test_session_switch_restores_left_dock_before_first_frame(ui_app, qtbot, monkeypatch, motion):
    """折叠会话与带插件的折叠会话来回切换，首帧即落位，旧动画不能再移动正文。"""
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.utils.design_tokens import Animations
    from tests.ui.test_history_first_paint import _make_messages, _seed_history

    tm, chat = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    slot = tm._global_left_wrapper
    qtbot.waitUntil(slot.isHidden)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: motion)
    reg = UIPluginRegistry.get_instance()
    previous = tm._current_view_session_id()
    dock, plain = [_seed_history(chat, _make_messages(1, False), f"dock-{motion}-{n}") for n in range(2)]
    for sid in (dock, plain):
        tm._sidebar_collapsed_by_scope[sid] = True
        tm._wb_visible_by_scope[sid] = False

    def geometry():
        return tm._splitter.sizes(), tm._sidebar_splitter.sizes()

    try:
        assert tm._bind_session(dock) is chat
        qtbot.wait(80)
        collapsed = geometry()
        _toggle_left_card(tm, "t-left-scope", True)
        qtbot.waitUntil(lambda: slot.isVisible() and not slot._host_animating)
        qtbot.wait(50)
        expanded = geometry()
        assert expanded[1][1] > 100
        for sid in (plain, dock, plain, dock):
            assert tm._bind_session(sid) is chat
            expected = expanded if sid == dock else collapsed
            assert tm._tab_panel._collapsed and slot.isVisible() == (sid == dock)
            assert not slot._host_animating and not slot._pending_host_hide
            assert geometry() == expected
            qtbot.wait(30)
            assert geometry() == expected
        qtbot.wait(300)
        assert geometry() == expanded

        # 两边在同一轮一起切换时，工作台把手也不应在下一拍挤动聊天区。
        tm._wb_visible_by_scope[plain] = True
        assert tm._bind_session(plain) is chat
        right = geometry()
        assert right[0][2] > 0 and right[1] == collapsed[1]
        qtbot.wait(50)
        assert geometry() == right
        assert tm._bind_session(dock) is chat
        assert geometry() == expanded
        qtbot.wait(50)
        assert geometry() == expanded
    finally:
        reg.unload_plugin("t-left-toggle")
        if previous:
            tm._bind_session(previous)
        qtbot.waitUntil(slot.isHidden)


@pytest.mark.ui
@pytest.mark.parametrize("collapsed", [False, True])
def test_session_switch_during_left_card_exit_keeps_sidebar_width(ui_app, qtbot, monkeypatch, collapsed):
    """退场时切会话，250 ms 后不能把动画中的临时宽度写回侧栏。"""
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.utils.design_tokens import Animations

    tm, window = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    monkeypatch.setattr(tm, "_sidebar_collapsed_for_scope", lambda scope: collapsed)
    tm.set_workbench_visible(False, animate=False)
    tm._tab_panel.set_collapsed(False)
    tm._on_sidebar_toggled(False, animate=False, auto=True)
    qtbot.wait(80)
    saved = tm._splitter.sizes()[0]
    monkeypatch.setattr(tm, "_saved_panel_frame_width", saved, raising=False)
    reg = UIPluginRegistry.get_instance()
    card_id = "t-left-switching"
    try:
        _toggle_left_card(tm, card_id, True)
        qtbot.waitUntil(lambda: tm._global_left_wrapper.width() > 100)
        qtbot.waitUntil(lambda: not tm._left_card_anim.state())
        reg.toggle_floating_card(card_id)
        qtbot.waitUntil(lambda: tm._global_left_wrapper._pending_host_hide)
        assert tm._splitter.sizes()[0] > saved
        tm._apply_active_window_switch(window, -1)
        qtbot.waitUntil(tm._global_left_wrapper.isHidden)
        qtbot.wait(300)
        assert tm._saved_panel_frame_width == saved
        assert tm._tab_panel._collapsed == collapsed
        if collapsed:
            assert tm._splitter.sizes()[0] < tm._tab_panel._auto_collapse_width
        else:
            assert abs(tm._splitter.sizes()[0] - saved) <= 2
    finally:
        reg.unload_plugin("t-left-toggle")
        if collapsed:
            tm._tab_panel.set_collapsed(False)
            tm._on_sidebar_toggled(False, animate=False, auto=True)


@pytest.mark.ui
def test_capability_card_reveals_stable_page_and_closes_without_second_animation(ui_app, qtbot, monkeypatch):
    """能力管理按展开宽度排版，收起时左栏直接接管，不先播放空容器动画。"""
    from pathlib import Path

    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要 Servo 宿主")
    tm, chat = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    reg = UIPluginRegistry.get_instance()
    key = "capability-manager"
    loaded = reg.is_loaded(key)
    slot, container = tm._global_left_wrapper, tm._global_left_container
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    try:
        assert reg.ensure_plugin_loaded(key, Path(__file__).resolve().parents[2] / "plugins" / key)
        tm._tab_panel._on_ui_plugin_clicked(key)
        page = reg.get_floating_card_widget(key, chat)
        qtbot.waitUntil(lambda: slot.isVisible() and slot.width() > 100)
        qtbot.waitUntil(lambda: not tm._left_card_anim.state() and not page._waiting_for_content, timeout=15000)
        width = page.width()
        assert width > 100

        page.changed()
        assert page._reload.isActive()
        page.run_action("capability:close")
        assert not page._reload.isActive()
        qtbot.waitUntil(
            lambda: container.isHidden() or bool(container._expand_animation and container._expand_animation.state())
        )
        assert container.isHidden()
        qtbot.waitUntil(slot.isHidden)

        tm._tab_panel._on_ui_plugin_clicked(key)
        qtbot.waitUntil(lambda: slot.isVisible() and bool(tm._left_card_anim.state()))
        anim = tm._left_card_anim
        for pct in (15, 35, 65):
            anim.setCurrentTime(anim.duration() * pct // 100)
            assert 0 < slot.width() < width
            assert abs(page.width() - width) <= 4
        qtbot.waitUntil(lambda: not anim.state())
        assert abs(page.width() - width) <= 4
        assert container.minimumWidth() < width
        tm._tab_panel._on_ui_plugin_clicked(key)
        qtbot.waitUntil(slot.isHidden)

        monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
        tm._tab_panel._on_ui_plugin_clicked(key)
        qtbot.waitUntil(lambda: page.isVisible() and page.width() > 100)
        assert not anim.state() and abs(page.width() - width) <= 4
        tm._tab_panel._on_ui_plugin_clicked(key)
        qtbot.waitUntil(slot.isHidden)
    finally:
        reg.hide_floating_card_globally(key)
        if not loaded:
            reg.unload_plugin(key)


@pytest.mark.ui
def test_sidebar_owns_layout_and_only_remembers_manual_width(ui_app, qtbot, monkeypatch):
    """单次开合只操作左栏，首次布局即终宽，临时挤压不覆盖拖拽记忆。"""
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.utils.design_tokens import Animations

    tm, chat = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    reg = UIPluginRegistry.get_instance()
    slot, container = tm._global_left_wrapper, tm._global_left_container
    key = "test-sidebar-owner"
    original = tm.size()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    tm.set_workbench_visible(False, animate=False)
    tm.resize(1430, 780)
    qtbot.waitUntil(slot.isHidden)
    widths, layouts = [], []

    class Panel(_DockCard):
        def resizeEvent(self, event):
            widths.append(event.size().width())
            super().resizeEvent(event)

    def watch(dock, label):
        expand = dock._do_expand

        def record():
            layouts.append(label)
            expand()

        monkeypatch.setattr(dock, "_do_expand", record)

    def show():
        reg.toggle_floating_card(key)
        qtbot.waitUntil(lambda: slot.isVisible() and slot.width() > 0 and not slot._host_animating)

    def hide():
        reg.toggle_floating_card(key)
        qtbot.waitUntil(slot.isHidden)

    try:
        reg.register_floating_card(key, key, Panel, "left", title="侧栏布局")
        watch(container, "left")
        watch(tm._global_bottom_container, "bottom")
        show()
        assert container._dock_splitter is tm._sidebar_splitter
        assert layouts == ["left"]
        assert widths and all(abs(w - widths[-1]) <= 4 for w in widths)
        before = slot.width()
        tm._on_splitter_manually_moved(tm._splitter.sizes()[0] + 90, 1)
        tm._on_splitter_idle()
        qtbot.waitUntil(lambda: slot.width() > before)
        manual = slot.width()
        hide()
        assert layouts == ["left", "left"]
        tm.resize(740, 780)
        show()
        assert slot.width() < manual
        hide()
        tm.resize(1430, 780)
        show()
        assert abs(slot.width() - manual) <= 4
        hide()
    finally:
        reg.unload_plugin(key)
        tm.resize(original)


@pytest.mark.ui
def test_reopen_left_card_before_exit_finishes(ui_app, qtbot, monkeypatch):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.utils.design_tokens import Animations

    tm, window = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    tm.set_workbench_visible(False, animate=False)
    tm._tab_panel.set_collapsed(False)
    tm._on_sidebar_toggled(False, animate=False, auto=True)
    qtbot.wait(80)
    saved = tm._splitter.sizes()[0]
    reg = UIPluginRegistry.get_instance()
    card_id = "t-left-reverse"
    slot = tm._global_left_wrapper
    try:
        _toggle_left_card(tm, card_id, True)
        qtbot.waitUntil(lambda: slot.width() > 100)
        qtbot.waitUntil(lambda: not tm._left_card_anim.state())
        expanded = slot.width()
        full_duration = tm._left_card_anim.duration()
        reg.toggle_floating_card(card_id)
        qtbot.waitUntil(lambda: slot._pending_host_hide)
        tm._left_card_anim.setCurrentTime(60)
        assert 0 < slot.width() < expanded
        reg.toggle_floating_card(card_id)
        qtbot.waitUntil(lambda: not slot._pending_host_hide and not tm._left_card_anim.state())
        assert tm._left_card_anim.duration() < full_duration
        assert tm._tab_panel._left_card_present and slot.isVisible()
        assert abs(slot.width() - expanded) <= 4
        reg.toggle_floating_card(card_id)
        qtbot.waitUntil(slot.isHidden)
        assert abs(tm._splitter.sizes()[0] - saved) <= 2
    finally:
        reg.unload_plugin("t-left-toggle")


@pytest.mark.ui
def test_left_card_tracks_sidebar_button_each_frame(ui_app, qtbot):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    tm = ui_app["tm"]
    tb = tm.titleBar
    if not tb._is_mac:
        pytest.skip("macOS 全尺寸标题栏")
    tm._tab_panel.set_collapsed(False)
    tm._on_sidebar_toggled(False, animate=False, auto=True)
    qtbot.wait(100)
    btn = tb._sidebar_btn
    card_id = "t-left-button"
    reg = UIPluginRegistry.get_instance()
    try:
        _toggle_left_card(tm, card_id, True)
        qtbot.waitUntil(lambda: tm._left_card_anim is not None and bool(tm._left_card_anim.state()))
        anim = tm._left_card_anim
        for pct in (25, 50, 75, 95, 100):
            anim.setCurrentTime(anim.duration() * pct // 100)
            assert tb.width() == max(tm._tab_panel.width(), tb.MAC_TRAFFIC_LIGHT_PAD + btn.width() + 8)
            button_rect = btn.rect().translated(btn.mapToGlobal(btn.rect().topLeft()))
            if any(r.intersects(button_rect) for r in tm._front_card_rects()):
                assert btn.icon().isNull(), pct
        assert btn.parentWidget() is tb and btn.isEnabled()
        right = tb._workbench_btn
        assert btn.mapTo(tm, btn.rect().center()).y() == right.mapTo(tm, right.rect().center()).y()
        assert not btn.icon().isNull() and not tb._sidebar_toggle_occluded
        assert tm.childAt(btn.mapTo(tm, btn.rect().center())) is btn
        btn.click()
        qtbot.waitUntil(tm._global_left_wrapper.isHidden)
        assert btn.isEnabled() and not btn.icon().isNull()
    finally:
        reg.unload_plugin("t-left-toggle")


@pytest.mark.ui
def test_history_rail_stays_visible_with_left_card(ui_app, qtbot):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.question_edge_navigator import QuestionPreview

    tm, chat = ui_app["tm"], ui_app["chat_window"]
    rail = chat._question_edge
    old_rows, old_session = rail.rows, rail.session_id
    card_id = "t-left-toggle-history"
    rail.set_questions([QuestionPreview("历史问题", "turn")], "left-card-test")
    try:
        qtbot.waitUntil(rail.surface.isVisible)
        _toggle_left_card(tm, card_id, True)
        qtbot.waitUntil(lambda: tm._global_left_wrapper.width() > 100)
        if tm.titleBar._is_mac:
            min_control_width = tm.titleBar.MAC_TRAFFIC_LIGHT_PAD + tm.titleBar._sidebar_btn.width() + 8
            qtbot.waitUntil(
                lambda: tm.titleBar.width() == max(tm._tab_panel.width(), min_control_width),
                timeout=3000,
            )
            assert tm.titleBar.width() < tm._tab_frame.width()
        # 停靠卡中的控件经常切换页面；其 Hide 和 ParentChange 不应影响会话刻度。
        child = QWidget(tm._global_left_wrapper)
        child.show()
        child.hide()
        assert rail.surface.isVisible()
        child.deleteLater()
        qtbot.wait(350)
        assert rail.surface.isVisible()
    finally:
        UIPluginRegistry.get_instance().unload_plugin("t-left-toggle")
        rail.set_questions(old_rows, old_session)


@pytest.mark.ui
def test_left_card_width_animates(ui_app, qtbot, monkeypatch):
    """开合是逐帧过渡：中间帧宽必须严格落在起止之间，且 TabPanel 不被拉宽。"""
    from plugins.qt_frontend.utils.design_tokens import Animations

    tm, mw = ui_app["tm"], ui_app["chat_window"]
    _make_chat_card(tm, mw, qtbot)
    monkeypatch.setattr(Animations, "motion_enabled", classmethod(lambda cls: True))
    card_id = "t-left-toggle-slide"
    tm.set_workbench_visible(False, animate=False)
    tm._tab_panel._collapsed = False
    tm._tab_panel._collapsed_by_squeeze = False
    tm._tab_panel.sync_collapsed_ui()
    # 从默认侧栏宽度开合，避免沿用前一用例拖宽后的尺寸，压缩可观测的动画行程。
    from plugins.qt_frontend.widgets.tab_manager_window import _DEFAULT_PANEL_WIDTH, _FRAME_PADDING_X

    tm._splitter.setSizes(tm._splitter_sizes_with_left(_DEFAULT_PANEL_WIDTH + _FRAME_PADDING_X))
    tm._saved_panel_frame_width = tm._splitter.sizes()[0]
    start_w = tm._splitter.sizes()[0]
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    reg = UIPluginRegistry.get_instance()
    widths = []
    panels = []
    # 模拟上一次关闭前保留的分配。隐藏槽位时 sizes() 仍返回全宽，
    # 重新显示后 splitter 会在首个动画节拍之前尝试按旧宽重排。
    tm._sidebar_splitter.setSizes([216, 84])
    try:
        _toggle_left_card(tm, card_id, True)
        for _ in range(24):
            qtbot.wait(10)
            sp = tm._sidebar_splitter
            frame_w = tm._splitter.sizes()[0]
            widths.append(frame_w)
            sizes = sp.sizes()
            slot = sizes[sp.indexOf(tm._global_left_wrapper)]
            panel_w = sizes[sp.indexOf(tm._tab_panel)]
            panels.append(panel_w)
            # 内层铺满外层：panel + 卡片槽 ≈ frame − padding。只改外层时多出的
            # 宽度会被 QSplitter 全塞给 TabPanel（列表被拉宽再弹回）。
            assert abs((panel_w + slot) - (frame_w - 4)) <= 12, f"内层几何自相矛盾：{panel_w}+{slot} vs {frame_w}"
    except Exception:
        reg.hide_floating_card_globally(card_id)
        raise
    end_w = widths[-1]
    assert end_w > start_w + 100, f"卡片区未展开：{start_w} → {end_w}"
    middle = [w for w in widths if start_w + 5 < w < end_w - 5]
    assert len(set(middle)) >= 3, f"未观察到逐帧过渡（疑似被最小尺寸钳住）：{widths}"
    # TabPanel 从展开宽平滑收到收起宽（不瞬切、也不反向弹）
    assert panels[-1] <= tm._tab_panel._collapsed_min_width + 6, f"TabPanel 未收到收起宽：{panels}"
    assert all(b <= a + 4 for a, b in zip(panels, panels[1:])), f"TabPanel 宽度出现反向弹跳：{panels}"

    # ── 关闭方向：同样逐帧回退，且内层几何始终自洽（TabPanel 不被撑到超过恢复宽）──
    # 先把恢复宽压到 250：默认恢复宽可能顶到 400 上限，「被多出空间拉宽」就测不出来。
    tm._saved_panel_frame_width = 250
    closes = []
    back_panels = []
    backs = []
    reg.toggle_floating_card(card_id)
    for _ in range(40):
        qtbot.wait(12)
        sp = tm._sidebar_splitter
        frame_w = tm._splitter.sizes()[0]
        closes.append(frame_w)
        sizes = sp.sizes()
        if len(sizes) < 2:
            continue
        slot = sizes[sp.indexOf(tm._global_left_wrapper)]
        panel_w = sizes[sp.indexOf(tm._tab_panel)]
        backs.append(slot)
        back_panels.append(panel_w)
        # TabPanel 不得被「卡片区让出的宽度」撑到超过恢复宽：否则表现为关闭
        # 瞬间 tab 列表先被拉宽再弹回。
        assert panel_w <= 254, f"关闭中 TabPanel 被拉宽到 {panel_w}（frame={frame_w} slot={slot}）"
    back_w = closes[-1]
    # 终值 = 强制恢复宽 250（不是展开前的 start_w：本用例把它压到了 250 以可测）
    assert abs(back_w - 250) <= 20, f"卡片区未收回：{end_w} → {back_w}"
    closing_middle = [w for w in closes if back_w + 5 < w < end_w - 5]
    assert len(set(closing_middle)) >= 3, f"关闭未逐帧过渡：{closes}"
    # 恢复宽是渐变上去的（250−4=246），不是瞬切到满宽
    assert back_panels[-1] >= 240, f"TabPanel 未恢复到恢复宽：{back_panels}"
    # 卡片区槽位一路收到 0（中途不得反弹回大值）
    assert all(b <= a + 8 for a, b in zip(backs, backs[1:])), f"卡片区槽位出现反弹：{backs}"
    assert backs[-1] <= 8, f"卡片区槽位未收到 0：{backs[-1]}"


@pytest.mark.ui
@pytest.mark.parametrize("state", ["maximize", "restore"])
def test_window_state_change_keeps_chat_text(ui_app, qtbot, state):
    """最大化/还原：状态切换期不得进卡片 resize 预览，也不得冻结内容区绘制。

    这里不采截屏像素：最大化后窗口走 DWM 合成，Qt5 的 screen.grabWindow 在本机
    拿不到 WebEngine 的硬件合成层（实测同一区域时有时无，属采集工具限制）。
    改为断言两条真实机制——进预览（正文换占位框）与冻结 updates（新露出区域
    停在窗口底色），两者都是用户可见闪烁的直接来源。
    """
    tm, mw = ui_app["tm"], ui_app["chat_window"]
    card = _make_chat_card(tm, mw, qtbot)
    if state == "restore":
        tm.showMaximized()
        qtbot.wait(700)
    bad = []
    try:
        tm.showNormal() if state == "restore" else tm.showMaximized()
        for _ in range(24):
            qtbot.wait(12)
            bad.append(
                (
                    bool(mw._resize_preview_active),
                    not tm._content_area.updatesEnabled(),
                    not card.viewer.isVisible(),
                )
            )
    finally:
        # 复位窗口几何：最大化态会污染后续用例的截屏采样（本机 maximized
        # 窗口的 WebEngine 硬件合成层采不到），也会让 tm.resize 失效。
        tm.showNormal()
        tm.resize(min(1200, QApplication.primaryScreen().availableGeometry().width()), 760)
        qtbot.wait(500)
        mw.chat_layout.removeWidget(card)
        card.hide()
        card.deleteLater()
    assert not tm.isMaximized(), f"{state}: 用例收尾后窗口仍处于最大化态"
    assert not any(p for p, _f, _v in bad), f"{state}: 切换期进入了 resize 预览（正文换占位）：{bad}"
    assert not any(f for _p, f, _v in bad), f"{state}: 切换期冻结了对话区绘制：{bad}"
    assert not any(v for _p, _f, v in bad), f"{state}: 切换期 viewer 被隐藏：{bad}"


@pytest.mark.ui
def test_history_header_actions_receive_clicks(ui_app, qtbot, ui_capture):
    from pathlib import Path

    from PyQt5.QtCore import QPoint, Qt

    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    tm, chat = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    card_id = "history-manager"
    plugin = Path(__file__).resolve().parents[2] / "plugins" / card_id
    loaded = registry.is_loaded(card_id)
    assert registry.ensure_plugin_loaded(card_id, plugin)
    try:
        registry.hide_floating_card_globally(card_id)
        registry.toggle_floating_card(card_id, main_widget=chat)
        page = registry.get_floating_card_widget(card_id, main_widget=chat)
        assert page is not None
        qtbot.waitUntil(page.isVisible, timeout=10000)
        qtbot.waitUntil(lambda: page._ready and page.view.width() > 100, timeout=10000)
        # 归档入口已移到网页底栏，关闭仍在右上角。通过真实命中控件发送点击，
        # 避免直接调用 RPC 绕过停靠卡、拖拽区或透明覆盖层。
        view = page.view
        surface = view.focusProxy() or view

        def click(point):
            def hit():
                return tm.childAt(view.mapTo(tm, point))

            qtbot.waitUntil(lambda: hit() is surface or surface.isAncestorOf(hit()))
            qtbot.mouseClick(hit(), Qt.MouseButton.LeftButton, pos=hit().mapFromGlobal(view.mapToGlobal(point)))

        ui_capture(tm, "history-dock")
        click(QPoint(38, view.height() - 15))
        qtbot.waitUntil(lambda: page._tab == "archived")
        # Python 先切换 tab，网页还要收到 RPC 响应并重排隐藏了筛选按钮的标题栏。
        qtbot.wait(250)
        click(QPoint(view.width() - 18, 19))
        qtbot.waitUntil(lambda: not page.isVisible())
    finally:
        registry.hide_floating_card_globally(card_id)
        # 隐藏浮动卡后，已加载的历史服务仍会在下一次刷新时接管共享侧栏。
        if not loaded:
            registry.unload_plugin(card_id)
            tm._update_shared_launcher()


@pytest.mark.ui
@pytest.mark.parametrize(
    "operation", ["inner", "outer", "workbench", "narrow", "expand", "reopen", "chat", "reverse", "button"]
)
def test_compact_sidebar_plugin_interactions(ui_app, qtbot, monkeypatch, operation):
    """窄栏插件不能被任何一层分隔条挤没。显式展开和关闭插件有不同的返回目标。"""
    from PyQt5.QtCore import Qt

    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets.tab_manager_window import _LEFT_CARD_MIN_VISIBLE_WIDTH

    tm, chat = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    reg = UIPluginRegistry.get_instance()
    slot, panel = tm._global_left_wrapper, tm._tab_panel
    key = "test-compact-rail"
    size, initial = tm.size(), panel._collapsed
    # 拖到最左端会记住工作台的最大宽度，后续用例仍要能双向拖动。
    remembered_width = tm._wb_width_memory
    session_width = getattr(chat, "_workbench_width_memory", 0)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: operation != "reopen")
    tm.set_workbench_visible(False, animate=False)
    tm.resize(1350, 780)
    qtbot.waitUntil(slot.isHidden)
    if not panel._collapsed:
        panel._toggle_sidebar()
    qtbot.waitUntil(lambda: not panel._animating)
    rail = tm._splitter.sizes()[0]
    reg.register_floating_card(key, key, QWidget, "left", title="侧栏插件")
    try:
        panel._on_ui_plugin_clicked(key)
        qtbot.waitUntil(lambda: slot.isVisible() and not slot._host_animating and panel._left_card_present)
        if operation in ("expand", "chat", "reverse", "button"):
            if operation == "button":
                button = tm.titleBar._sidebar_btn
                assert tm.childAt(button.mapTo(tm, button.rect().center())) is button
                qtbot.mouseClick(button, Qt.LeftButton)
            elif operation == "chat":
                from plugins.qt_frontend.widgets.tab_manager_window import CHAT_TAB_ID

                tm.titleBar.set_active_tab(CHAT_TAB_ID)
                assert panel._collapsed
                button = tm.titleBar._tabs[CHAT_TAB_ID]
                assert button.isVisible() and button.isEnabled()
                assert "展开会话列表" in button.toolTip()
                qtbot.mouseClick(button, Qt.LeftButton)
                assert button.toolTip() == button.accessibleName()
            else:
                qtbot.mouseDClick(tm._splitter_left_handle, Qt.LeftButton)
            if operation == "reverse":
                qtbot.waitUntil(lambda: slot._pending_host_hide)
                tm._left_card_anim.setCurrentTime(tm._left_card_anim.duration() // 3)
                tm._toggle_sidebar_from_handle()
                qtbot.waitUntil(slot.isHidden)
                assert panel._collapsed and tm._splitter.sizes()[0] == rail
                return
            qtbot.waitUntil(slot.isHidden)
            assert not panel._collapsed and not tm._sidebar_collapsed_by_scope[tm._wb_scope_key()]
            assert tm._splitter.sizes()[0] > rail + 100
            return
        if operation == "inner":
            tm._sidebar_splitter.moveSplitter(1000, 1)
        elif operation == "outer":
            tm._splitter.moveSplitter(0, 1)
            assert slot.visibleRegion().boundingRect().width() >= _LEFT_CARD_MIN_VISIBLE_WIDTH, (
                tm._splitter.sizes(), tm._sidebar_splitter.sizes()
            )
            tm._on_splitter_idle()
        elif operation == "narrow":
            tm.resize(600, 780)
            qtbot.wait(180)
            tm.set_workbench_visible(True, animate=False)
        elif operation == "workbench":
            tm.set_workbench_visible(True, animate=False)
            tm._splitter.moveSplitter(0, 2)
            tm.resize(710, 780)
            qtbot.waitUntil(lambda: not tm.is_workbench_visible())
        else:
            tm._splitter.moveSplitter(0, 1)
            tm._on_splitter_idle()
            panel._on_ui_plugin_clicked(key)
            qtbot.waitUntil(slot.isHidden)
            panel._on_ui_plugin_clicked(key)
            qtbot.waitUntil(lambda: slot.isVisible() and panel._left_card_present)
        qtbot.wait(80)
        assert slot.visibleRegion().boundingRect().width() >= _LEFT_CARD_MIN_VISIBLE_WIDTH, (
            tm._splitter.sizes(), tm._sidebar_splitter.sizes()
        )
        panel._on_ui_plugin_clicked(key)
        qtbot.waitUntil(slot.isHidden)
        if operation != "inner":
            assert panel._collapsed and tm._splitter.sizes()[0] == rail
    finally:
        reg.hide_floating_card_globally(key)
        qtbot.waitUntil(slot.isHidden)
        reg.unload_plugin(key)
        tm.set_workbench_visible(False, animate=False)
        tm._wb_width_memory = remembered_width
        chat._workbench_width_memory = session_width
        tm.resize(size)
        if panel._collapsed != initial:
            panel._toggle_sidebar()
        qtbot.waitUntil(lambda: not panel._animating)


@pytest.mark.ui
def test_new_session_keeps_manual_collapsed_sidebar(ui_app, qtbot, monkeypatch):
    """手动收起侧栏后切到无记录的新会话，不得被强制展开。"""
    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets import tab_panel as tab_panel_module
    from tests.ui.test_history_first_paint import _make_messages, _seed_history

    tm, chat = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    cfg = tab_panel_module.base_settings()
    saved_pref = cfg.ui_sidebar_collapsed.value
    previous = tm._current_view_session_id()
    panel = tm._tab_panel
    manual, fresh = [_seed_history(chat, _make_messages(1, False), f"manual-sidebar-{n}") for n in range(2)]
    try:
        assert tm._bind_session(manual) is chat
        qtbot.wait(80)
        if panel._collapsed:
            panel._toggle_sidebar()  # 先展开，构造「手动操作」前态
            qtbot.wait(80)
        panel._toggle_sidebar()  # 手动收起侧栏
        qtbot.waitUntil(lambda: not panel._animating)
        assert panel._collapsed and tm._last_manual_sidebar_collapsed is True
        assert fresh not in tm._sidebar_collapsed_by_scope
        assert tm._bind_session(fresh) is chat
        qtbot.wait(120)
        assert panel._collapsed, "新会话 scope 无记录时不得强制展开人工收起的侧栏"
        assert tm._sidebar_collapsed_by_scope[fresh] is True
    finally:
        cfg.ui_sidebar_collapsed.value = saved_pref
        if previous:
            tm._bind_session(previous)
