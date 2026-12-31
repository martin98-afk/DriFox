"""首次展示、动画反向、关闭中断和减少动效的交互回归。"""

from PyQt5.QtWidgets import QVBoxLayout, QWidget

from plugins.qt_frontend.qt.dialogs import MaskDialogBase
from plugins.qt_frontend.qt.info_bar import InfoBar, InfoBarManager, InfoBarPosition
from plugins.qt_frontend.utils.design_tokens import Animations


def _host(qtbot):
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(900, 600)
    host.show()
    return host


def test_native_welcome_present_on_first_show(qtbot, monkeypatch):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.message_card import _EmptyWelcomeViewer, create_welcome_card

    registry = UIPluginRegistry.get_instance()
    monkeypatch.setattr(registry, "_welcome_tabs", {})
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host = _host(qtbot)
    host.hide()
    card = create_welcome_card(parent=host)
    QVBoxLayout(host).addWidget(card)
    assert card.viewer is None
    host.show()
    assert isinstance(card.viewer, _EmptyWelcomeViewer)
    assert card.graphicsEffect() is None
    assert card._viewer_layout.count() == 1
    assert card.viewer.isVisible() and card.viewer._title.text() == card._welcome_greeting
    viewer = card.viewer
    host.hide()
    host.show()
    assert card.viewer is viewer


def test_plugin_welcome_preserves_deferred_web_load(qtbot, monkeypatch):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.message_card import create_welcome_card

    registry = UIPluginRegistry.get_instance()
    monkeypatch.setattr(registry, "_welcome_tabs", {})
    registry.register_welcome_tab("feedback", "custom", "动态", lambda ctx: "<p>内容</p>")
    host = _host(qtbot)
    card = create_welcome_card(parent=host, mode="custom")
    card.show()
    assert card.viewer is None
    assert "内容" in (card._pending_welcome_md or "")


def test_mask_fades_only_card_and_reverses_without_flash(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host = _host(qtbot)
    dialog = MaskDialogBase(host)
    dialog.widget.setFixedSize(360, 180)
    results = []
    dialog.finished.connect(results.append)
    dialog.show()
    assert dialog.graphicsEffect() is None
    dialog._fade.setCurrentTime(45)
    opacity = dialog._opacity
    assert 0 < opacity < 1
    dialog.accept()
    dialog.reject()
    assert dialog._opacity == opacity
    dialog._fade.setCurrentTime(dialog._fade.duration())
    assert results == [dialog.Accepted]
    assert not dialog._deadline.isActive() and not dialog.isVisible()
    dialog.show()
    dialog._fade.setCurrentTime(dialog._fade.duration())
    shadow = dialog.widget.graphicsEffect()
    assert dialog._opacity == 1 and shadow is not None and shadow.isEnabled()
    dialog.hide()
    assert not dialog._fade.state()


def test_mask_reduced_motion_finishes_synchronously(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    host = _host(qtbot)
    dialog = MaskDialogBase(host)
    dialog.show()
    assert not dialog._fade.state() and dialog.graphicsEffect() is None
    dialog.reject()
    assert not dialog.isVisible() and not dialog._deadline.isActive()
    dialog.show()
    dialog.done(result=dialog.Accepted)
    assert not dialog.isVisible() and dialog.result() == dialog.Accepted


def test_notification_stack_closes_gap_and_honors_resize(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host = _host(qtbot)
    first = InfoBar.info("提示", "已保存", duration=-1, parent=host)
    second = InfoBar.success("完成", "已导入 50 个模型", duration=-1, parent=host)
    motion = InfoBarManager.make(first.position).infoBars[host].motion
    motion.setCurrentTime(motion.duration())
    assert second.y() == first.geometry().bottom() + 9
    start = second.y()
    first.close()
    assert second.y() == start and motion.state()
    motion.setCurrentTime(40)
    assert 14 < second.y() < start
    host.resize(620, 480)
    assert second.y() == 14 and second.x() == (620 - second.width()) // 2
    assert not motion.state()
    second.hide()
    assert not second._timer.isActive()


def test_notification_reduced_motion_and_manual_placement(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    host = _host(qtbot)
    bottom = InfoBar.warning("提示", "检查配置", position=InfoBarPosition.BOTTOM, parent=host)
    assert bottom.geometry().bottom() == host.height() - 15
    assert not InfoBarManager.make(bottom.position).infoBars[host].motion.state()
    custom = InfoBar.info("居中", "手动布局", position=InfoBarPosition.NONE, parent=host)
    custom.move(62, 43)
    host.resize(680, 500)
    assert (custom.x(), custom.y()) == (62, 43)
    assert host not in InfoBarManager.make(custom.position).infoBars


def test_toolbar_skips_empty_tooltips_but_late_text_works(qtbot):
    from plugins.qt_frontend.widgets.simple_hover_tooltip import batch_install_hover_tooltips, get_hover_filter

    host = _host(qtbot)
    empty = QWidget(host)
    early = QWidget(host)
    early.setToolTip("启动")
    batch_install_hover_tooltips(host, only_with_text=True)
    assert get_hover_filter(empty) is None
    assert get_hover_filter(early) is not None
    empty.setToolTip("稍后设置")
    assert get_hover_filter(empty) is not None


def test_dialog_content_spacing_and_rapid_confirm(qtbot, monkeypatch):
    from PyQt5.QtWidgets import QLabel, QPushButton

    from plugins.qt_frontend.widgets.common_dialogs import ConfirmDialog

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host = _host(qtbot)
    dialog = ConfirmDialog("保存项目", "更新当前项目设置。", parent=host)
    dialog.show()
    dialog._fade.setCurrentTime(dialog._fade.duration())
    label = next(item for item in dialog.widget.findChildren(QLabel) if item.text().startswith("更新"))
    button = next(item for item in dialog.widget.findChildren(QPushButton) if item.text() == "确认")
    chosen = []
    dialog.confirmed.connect(lambda: chosen.append("yes"))
    button.click()
    button.click()
    assert chosen == ["yes"]
    assert button.y() - label.geometry().bottom() >= 16


def test_notification_uses_available_width_before_wrapping(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    host = _host(qtbot)
    bar = InfoBar.info("正在导入", "已处理 12 个文件，共 36 个", duration=-1, parent=host)
    layout = bar.layout()
    assert layout is not None
    layout.activate()
    detail = bar.contentLabel
    assert detail.width() >= detail.fontMetrics().horizontalAdvance(detail.text())
    host.resize(300, 450)
    layout.activate()
    assert bar.width() <= 272
    assert detail.height() >= detail.heightForWidth(detail.width())
    assert bar.x() >= 14
    host.resize(900, 600)
    layout.activate()
    assert detail.width() >= detail.fontMetrics().horizontalAdvance(detail.text())


def test_notification_added_during_compaction_stays_clear(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host = _host(qtbot)
    first, second = [InfoBar.info("已保存", "设置已更新", duration=-1, parent=host) for _ in range(2)]
    motion = InfoBarManager.make(first.position).infoBars[host].motion
    motion.setCurrentTime(motion.duration())
    first.close()
    third = InfoBar.info("正在更新", "刷新模型", duration=-1, parent=host)
    for t in (0, 20, 45, 80, 120):
        motion.setCurrentTime(t)
        assert third.y() > second.geometry().bottom()


def test_hover_uses_latest_text_and_one_active_guard(qtbot, monkeypatch):
    from PyQt5.QtCore import QEvent, QTimer
    from PyQt5.QtGui import QCursor

    from plugins.qt_frontend.widgets.simple_hover_tooltip import get_hover_filter

    host = _host(qtbot)
    host.setToolTip("启动")
    hover = get_hover_filter(host)
    assert hover is not None
    monkeypatch.setattr(QCursor, "pos", lambda: host.mapToGlobal(host.rect().center()))
    hover.eventFilter(host, QEvent(QEvent.Type.Enter))
    host.setToolTip("停止")
    assert hover._timer is not None
    hover._timer.stop()
    hover._on_timeout()
    tip = hover._tooltip
    assert tip is not None and tip.isVisible() and tip._text == "停止"
    timers = hover.findChildren(QTimer) + tip.findChildren(QTimer)
    assert sum(timer.isActive() for timer in timers) == 1
    host.setToolTip("")
    assert not tip.isVisible()
    assert not any(timer.isActive() for timer in timers)


def test_hover_recreates_evicted_tooltip(qtbot):
    from PyQt5 import sip

    from plugins.qt_frontend.widgets.simple_hover_tooltip import get_hover_filter

    host = _host(qtbot)
    host.setToolTip("查看")
    hover = get_hover_filter(host)
    assert hover is not None
    old = hover._get_tooltip()
    sip.delete(old)
    assert not sip.isdeleted(hover._get_tooltip())


def test_notification_stack_reflows_after_deleted_sibling(qtbot, monkeypatch):
    from PyQt5 import sip

    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    host = _host(qtbot)
    first, second = [InfoBar.info("提示", "已保存", duration=-1, parent=host) for _ in range(2)]
    sip.delete(first)
    third = InfoBar.info("正在更新", "刷新模型", duration=-1, parent=host)
    assert second.y() == 14
    assert third.y() == second.geometry().bottom() + 9


def test_notification_updates_text_and_reflows_below(qtbot, monkeypatch):
    from PyQt5.QtCore import Qt

    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    host = _host(qtbot)
    host.resize(420, 500)
    first = InfoBar.info("提示", "开始", orient=Qt.Orientation.Vertical, duration=-1, parent=host)
    second = InfoBar.info("下一个", "准备中", duration=-1, parent=host)
    top = second.y()
    first.contentLabel.setText("请在能力管理中检查该服务的连接状态，再重新尝试连接。")
    qtbot.waitUntil(lambda: second.y() > top, timeout=600)
    assert second.y() == first.geometry().bottom() + 9
    assert first.contentLabel.height() >= first.contentLabel.heightForWidth(first.contentLabel.width())


def test_notification_burst_does_not_push_newest_outside_host(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host = _host(qtbot)
    for position in (InfoBarPosition.TOP, InfoBarPosition.BOTTOM):

        def add():
            return InfoBar.success("导出成功", "已保存", position=position, duration=-1, parent=host)

        bars = [add() for _ in range(3)]
        for _ in range(16):
            bars.pop(0).close()
            bars.append(add())
            assert all(host.rect().contains(bar.geometry()) for bar in bars)
            assert all(not a.geometry().intersects(b.geometry()) for a, b in zip(bars, bars[1:]))
        for bar in bars:
            bar.close()


def test_notice_follows_content_and_preserves_pending_actions(qtbot):
    from PyQt5.QtCore import QRect, Qt
    from PyQt5.QtWidgets import QPushButton

    host = _host(qtbot)
    area = QRect(300, 50, 340, 218)
    host.notification_area = lambda: area
    first = InfoBar.info("模型列表", "换行说明\n" * 24, parent=host, duration=-1)
    qtbot.waitUntil(lambda: area.contains(first.geometry()))
    assert first._detail_scroll.verticalScrollBar().maximum() > 0
    second = InfoBar.warning("等待确认", "请选择模型", parent=host, duration=-1, position=InfoBarPosition.TOP_RIGHT)
    choose = QPushButton("选择模型", second)
    second.addWidget(choose)
    qtbot.waitUntil(lambda: second.visibleRegion().isEmpty())
    assert not choose.isEnabled()
    qtbot.mouseClick(first.closeButton, Qt.LeftButton)
    qtbot.waitUntil(lambda: area.contains(second.geometry()) and choose.isEnabled())
    area = QRect(360, 40, 260, 200)
    qtbot.waitUntil(lambda: area.contains(second.geometry()))
    assert host.childAt(choose.mapTo(host, choose.rect().center())) is choose
    with qtbot.waitSignal(choose.clicked):
        qtbot.mouseClick(choose, Qt.LeftButton)


def test_same_transient_notice_restarts_only_its_own_timer(qtbot):
    host = _host(qtbot)
    host.notification_area = host.rect
    saved = InfoBar.success("已保存", parent=host)
    assert InfoBar.success("已保存", parent=host) is saved
    assert InfoBar.warning("已保存", parent=host) is not saved
    assert InfoBar.success("已保存", parent=host, duration=-1) is not saved


def test_notice_reuse_precedes_widget_creation_and_preserves_actions(qtbot):
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QPushButton

    host = _host(qtbot)
    host.notification_area = host.rect
    saved = InfoBar.success("已保存", parent=host)
    for _ in range(25):
        assert InfoBar.success("已保存", parent=host) is saved
    assert host.findChildren(InfoBar) == [saved]
    saved.addWidget(QPushButton("打开", saved))
    other = InfoBar.success("已保存", parent=host)
    assert other is not saved
    assert InfoBar.success("已保存", orient=Qt.Vertical, parent=host) is not other
    assert InfoBar.success("已保存", isClosable=False, parent=host) is not other


def test_overflow_notifications_only_listen_for_visible_items(qtbot, monkeypatch):
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QPushButton

    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    host = _host(qtbot)
    host.resize(620, 150)
    host.notification_area = host.rect
    button = QPushButton("继续", host)
    button.setGeometry(host.rect())
    button.show()
    bars = [InfoBar.info("导入", f"文件 {i}", parent=host) for i in range(8)]
    group = InfoBarManager.make(bars[0].position).infoBars[host]
    pointer = group.pointer
    assert bars[0]._waiting
    assert set(pointer.bars) == {bar for bar in bars if not bar._waiting}
    for bar in reversed(bars):
        assert bar in pointer.bars
        with qtbot.waitSignal(button.clicked), qtbot.waitSignal(bar.closedSignal):
            qtbot.mouseClick(button, Qt.LeftButton, pos=bar.geometry().center())
        assert not bar.isVisible()
    assert not pointer.bars and not group


def test_modal_window_pointer_does_not_close_notice_behind_it(qtbot, monkeypatch):
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QDialog

    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    host = _host(qtbot)
    host.notification_area = host.rect
    bar = InfoBar.info("已复制", parent=host)
    dialog = QDialog(host, Qt.Dialog | Qt.FramelessWindowHint)
    dialog.setGeometry(host.geometry())
    dialog.show()
    pos = dialog.mapFromGlobal(host.mapToGlobal(bar.geometry().center()))
    assert dialog.rect().contains(pos)
    qtbot.mouseClick(dialog, Qt.LeftButton, pos=pos)
    assert bar.isVisible()
    dialog.close()
    bar.close()


def test_passive_notice_preserves_underlying_target_and_layout(qtbot):
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QPushButton

    host = _host(qtbot)
    host.notification_area = host.rect
    button = QPushButton("恢复默认", host)
    button.setGeometry(host.rect())
    button.show()
    before = button.geometry()
    bar = InfoBar.success("已复制", "参数已复制", parent=host)
    point = bar.geometry().center()
    assert button.geometry() == before and host.childAt(point) is button
    with qtbot.waitSignal(button.clicked), qtbot.waitSignal(bar.closedSignal):
        qtbot.mouseClick(host.childAt(point), Qt.LeftButton, pos=point)
    assert button.geometry() == before


def test_timed_notice_with_action_stays_clickable(qtbot):
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QPushButton

    host = _host(qtbot)
    host.notification_area = host.rect
    bar = InfoBar.warning("消息未发送", "请先选择模型", parent=host)
    action = QPushButton("选择模型", bar)
    bar.addWidget(action)
    qtbot.waitUntil(lambda: host.childAt(action.mapTo(host, action.rect().center())) is action)
    with qtbot.waitSignal(action.clicked):
        qtbot.mouseClick(action, Qt.LeftButton)
    assert bar.isVisible()


def test_scrollable_notice_waits_while_reading(qtbot):
    from PyQt5.QtCore import QEvent
    from PyQt5.QtWidgets import QApplication

    host = _host(qtbot)
    host.notification_area = host.rect
    bar = InfoBar.info("团队模板", "可滚动说明\n" * 50, parent=host, duration=1000)
    assert bar._detail_scroll is not None
    QApplication.sendEvent(bar, QEvent(QEvent.Enter))
    assert not bar._timer.isActive()
    QApplication.sendEvent(bar, QEvent(QEvent.Leave))
    assert bar._timer.isActive()
    bar.close()
