"""CustomTitleBar 单元测试：tab 增删/激活/信号/主题刷新/mac 分支"""

import sys

import pytest
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.custom_title_bar import CustomTabButton, CustomTitleBar

# 内置常驻「聊天」tab id（与 tab_manager_window.CHAT_TAB_ID 一致）
CHAT = "chat"


@pytest.fixture
def container(qtbot):
    """顶栏宿主（模拟窗口）"""
    w = QWidget()
    qtbot.addWidget(w)
    return w


def test_instantiates_with_system_buttons(qtbot, container):
    """实例化：标题栏尺寸和系统按钮由当前平台决定。"""
    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    assert CustomTitleBar.HEIGHT == 38
    assert tb.minimumHeight() == 38
    assert tb.minBtn is not None and tb.maxBtn is not None and tb.closeBtn is not None
    assert tb._is_mac is (sys.platform == "darwin")
    # 顶栏走极简：不再显示品牌（DriFox + 版本号）
    assert not hasattr(tb, "_brand_title")
    assert not hasattr(tb, "_brand_version")


def test_windows_sidebar_stays_in_brand_row(qtbot, container, monkeypatch):
    """模拟非 macOS 布局，系统窗口按钮仍在右侧，左栏没有交通灯占位。"""
    from types import SimpleNamespace

    from PyQt5.QtCore import QSize
    from PyQt5.QtWidgets import QVBoxLayout

    from plugins.qt_frontend.widgets import custom_title_bar as module

    monkeypatch.setattr(module, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(module, "_IS_MAC", False)
    container.resize(1024, 640)
    rail = QWidget(container)
    rail.setFixedSize(52, 540)
    QVBoxLayout(rail).setContentsMargins(0, 0, 0, 0)
    bar = module.CustomTitleBar(container, sidebar_pages=True)
    bar.mount_sidebar_pages(rail)
    bar.add_tab(CHAT, "编码")
    container.show()
    qtbot.waitUntil(lambda: bar._tab_container.width() == rail.width())
    assert bar._brand_row.height() == 42 and bar._brand_row.isAncestorOf(bar._sidebar_btn)
    assert bar._sidebar_btn.size() == bar._workbench_btn.size() == QSize(30, 28)
    assert bar._sidebar_btn.iconSize() == bar._workbench_btn.iconSize() == QSize(17, 17)
    assert bar._tabs[CHAT].width() == 30
    for button in (bar._workbench_btn, bar.minBtn, bar.maxBtn, bar.closeBtn):
        assert bar.window_controls.isAncestorOf(button) and button.isVisible()


def test_sidebar_button_transparent_style(qtbot, container):
    """侧栏折叠按钮：透明背景无边框，refresh_style 后样式非空"""
    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    tb.refresh_style()
    qss = tb._sidebar_btn.styleSheet()
    assert qss != ""
    assert "background: transparent" in qss
    assert "border: none" in qss


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS 使用系统交通灯")
def test_window_buttons_keep_edge_clicks_and_restore_icon(qtbot, container):
    from PyQt5.QtCore import QPoint, Qt
    from plugins.qt_frontend.utils.appearance import get_icon

    bar = CustomTitleBar(container)
    container.show()
    for button in (bar.minBtn, bar.maxBtn, bar.closeBtn):
        assert button.iconSize() == bar._sidebar_btn.iconSize()
        assert not bar.canDrag(button.mapTo(bar, QPoint(1, 1)))

    def click_edge(button):
        qtbot.mouseClick(button, Qt.LeftButton, pos=QPoint(1, 1))

    click_edge(bar.maxBtn)
    qtbot.waitUntil(container.isMaximized)
    assert bar.maxBtn.icon().cacheKey() == get_icon("窗体-向下还原").cacheKey()
    click_edge(bar.maxBtn)
    qtbot.waitUntil(lambda: not container.isMaximized())
    assert bar.maxBtn.icon().cacheKey() == get_icon("窗体-最大化").cacheKey()
    click_edge(bar.minBtn)
    qtbot.waitUntil(container.isMinimized)
    container.showNormal()
    click_edge(bar.closeBtn)
    assert not container.isVisible()


def test_add_tab_sets_active_and_emits_signal(qtbot, container):
    """add_tab 后首个 tab 自动激活；点击发射 tab_clicked 并切激活态"""
    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    tb.add_tab("chat", "聊天")
    tb.add_tab("channel", "频道")

    # 首个 tab 自动激活
    assert tb._active_id == "chat"

    received = []
    tb.tab_clicked.connect(received.append)
    tb._tabs["channel"].clicked.emit("channel")
    assert received == ["channel"]
    assert tb._active_id == "channel"
    assert tb._tabs["channel"]._active is True
    assert tb._tabs["chat"]._active is False


def test_add_tab_with_callback(qtbot, container):
    """add_tab 的 on_click 回调随点击触发"""
    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    hits = []
    tb.add_tab("chat", "聊天", on_click=lambda: hits.append(1))
    tb._tabs["chat"].clicked.emit("chat")
    assert hits == [1]


def test_remove_tab_reactivates_remaining(qtbot, container):
    """移除激活 tab 后自动激活剩余第一个；移除不存在的 id 不崩"""
    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    tb.add_tab("a", "A")
    tb.add_tab("b", "B")
    tb.remove_tab("a")
    assert "a" not in tb._tabs
    assert tb._active_id == "b"
    tb.remove_tab("nonexistent")  # 不抛异常
    tb.remove_tab("b")
    assert tb._active_id is None


def test_closable_tab_emits_close_signal(qtbot, container):
    """closable=True 的 tab 有 × 钮：点击只发 tab_close_clicked，不切换 tab

    full 卡片 tab 为非常驻可关闭形态；常驻 tab（聊天/插件页）无 × 钮。"""
    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    tb.add_tab(CHAT, "聊天")
    tb.add_tab("usage", "用量统计", closable=True)

    # 形态差异：× 钮仅 closable tab 存在
    assert tb._tabs[CHAT]._close_btn is None
    assert tb._tabs["usage"]._close_btn is not None

    closes, clicks = [], []
    tb.tab_close_clicked.connect(closes.append)
    tb.tab_clicked.connect(clicks.append)
    tb._tabs["usage"]._close_btn.click()
    assert closes == ["usage"]
    # × 点击不触发整卡切换（子按钮事件不传播给父 widget）
    assert clicks == []
    assert tb._active_id == CHAT


def test_refresh_style_applies_label_qss(qtbot, container):
    """refresh_style 后 tab 文字字体与颜色都已写入 label QSS

    ★ 字体与颜色必须同走 QSS：label 带 styleSheet 时，父级/全局 repolish
    会用 QSS 缓存的 palette 重写 widget palette，只靠 setPalette 的颜色会
    被打回旧值（表现为「切主题后鼠标划过才变色」）。
    """
    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    tb.add_tab("chat", "聊天")
    tb.refresh_style()
    qss = tb._tabs["chat"]._label.styleSheet()
    assert "font-size:" in qss
    assert "font-family:" in qss
    assert "color: rgb(" in qss


def test_tab_active_animates_progress(qtbot, container):
    """选中态切换：_active 立即翻转，底色进度由动画从 0 走向 1"""
    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    tb.add_tab("chat", "聊天")
    tb.add_tab("usage", "用量")
    btn = tb._tabs["usage"]

    assert btn._active is False
    assert btn._active_t == 0.0

    tb.set_active_tab("usage")
    assert btn._active is True  # 状态立即翻转
    assert btn._anim_active.state() == btn._anim_active.Running  # 进度走动画

    # 动画结束后进度收拢到 1
    btn._anim_active.stop()
    btn._anim_active.setCurrentTime(btn._anim_active.duration())
    assert btn._active_t == 1.0


def test_set_active_heals_stuck_progress(qtbot, container):
    """进度卡在中途时，重复 set_active 必须补一次收尾（早期版本是 no-op）

    场景：动画被新事件打断后 ``_active_t`` 停在 0.4，此时若因为「意图没变」
    就直接 return，高亮会永久停在半亮状态、再也无法自愈——这就是
    「选中效果卡住」的成因。
    """
    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    tb.add_tab("chat", "聊天")
    btn = tb._tabs["chat"]

    # 人为把进度卡在中途（模拟动画被打断）
    btn._anim_active.stop()
    btn._active_t = 0.4

    tb.set_active_tab("chat")  # 意图未变，但进度没到位 → 必须重启
    assert btn._anim_active.state() == btn._anim_active.Running


def test_set_active_is_noop_when_settled(qtbot, container):
    """进度已到位时重复 set_active 不重启动画

    反向保险：若每次都无条件重启，缓动曲线会被反复重置，进度永远走不到
    1.0（表现为 hover / 选中淡入永远差一口气）。
    """
    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    tb.add_tab("chat", "聊天")
    btn = tb._tabs["chat"]

    btn._anim_active.stop()
    btn._active_t = 1.0
    tb.set_active_tab("chat")
    assert btn._anim_active.state() != btn._anim_active.Running


def test_sync_tab_hover_picks_the_tab_under_cursor(qtbot, container, monkeypatch):
    """hover 由光标位置仲裁：至多一个 tab 处于 hover，且是光标下那一个

    ★ 覆盖的是「增删 tab / 居中重排让整组 tab 在光标静止时平移，Qt 不补发
    enter/leave」这一类顽疾——单靠事件边沿无法自愈，必须按 QCursor 重算。
    """
    from PyQt5.QtCore import QPoint

    from plugins.qt_frontend.widgets import custom_title_bar

    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    tb.add_tab("chat", "聊天")
    tb.add_tab("usage", "用量")
    container.resize(900, 400)
    container.show()
    qtbot.wait(30)  # 等布局跑完，否则 rect 还是默认几何

    target = tb._tabs["usage"]
    gp = target.mapToGlobal(target.rect().center())
    monkeypatch.setattr(custom_title_bar.QCursor, "pos", staticmethod(lambda: QPoint(gp)))

    tb.sync_tab_hover()
    assert [tid for tid, b in tb._tabs.items() if b._hovered] == ["usage"]

    # 光标移出 tab 区：所有 hover 清空（leaveEvent 可能收不到，靠这层兜底）
    monkeypatch.setattr(
        custom_title_bar.QCursor, "pos", staticmethod(lambda: QPoint(-500, -500))
    )
    tb.sync_tab_hover()
    assert not any(b._hovered for b in tb._tabs.values())


def test_add_and_remove_tab_schedule_hover_resync(qtbot, container):
    """增删 tab 会排一次 hover 重算（合并到同一事件循环，只排一次）"""
    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    tb._hover_sync_pending = False

    tb.add_tab("chat", "聊天")
    assert tb._hover_sync_pending is True

    tb._hover_sync_pending = False
    tb.add_tab("usage", "用量")
    tb.remove_tab("usage")
    assert tb._hover_sync_pending is True


def test_theme_refresh_color_survives_parent_qss_repolish(qtbot, container, monkeypatch):
    """主题刷新后 tab 文字色不能被子控件 QSS repolish 打回旧值

    回归：颜色曾走 QPalette，但 label 由 QSS 管辖，父容器重设 QSS（主题
    刷新链路必做）会用 QSS 缓存的 palette 重写 widget palette，切主题后
    tab 文字保持旧色，直到 hover 触发下一次 setPalette 才恢复。
    """
    from plugins.qt_frontend.utils.design_tokens import Colors

    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    tb.add_tab(CHAT, "聊天")
    tb.add_tab("other", "其他")
    btn = tb._tabs["other"]  # 非激活 tab（t=0 → TEXT_SECONDARY）
    btn._anim_active.stop()
    btn._active_t = 0.0
    container.show()
    qtbot.wait(20)

    monkeypatch.setattr(Colors, "TEXT_SECONDARY", "#001122")
    monkeypatch.setattr(Colors, "TEXT_PRIMARY", "#334455")
    btn.refresh_style()
    assert "color: rgb(0, 17, 34)" in btn._label.styleSheet()

    # 主题刷新链路里 CustomTitleBar.refresh_style 会重设 tab 容器 QSS
    tb._tab_container.setStyleSheet(
        "QWidget#titlebarTabSegment { background: transparent; border: none; }"
    )
    qtbot.wait(20)
    assert "color: rgb(0, 17, 34)" in btn._label.styleSheet()


def test_font_scale_change_reapplies_label_font(qtbot, container, monkeypatch):
    """字号 delta 变化（_font_size 不变）也要重设 label 字体

    回归：旧缓存 key 只看未缩放的 _font_size，改 ui_font_size 后 key 不变，
    tab 字号永远停在旧值。
    """
    from plugins.qt_frontend.widgets import custom_title_bar as ctb

    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    tb.add_tab(CHAT, "聊天")
    btn = tb._tabs[CHAT]

    monkeypatch.setattr(ctb, "scale_font_size", lambda n: int(n) + 9)
    btn.refresh_style()
    assert f"font-size: {CustomTabButton.BASE_FONT_SIZE + 9}px" in btn._label.styleSheet()


def test_label_color_written_to_qss_and_cached(qtbot, container):
    """文字色写 label QSS；同进度命中缓存，只在新量化档位重设

    颜色必须与字体同走 QSS：QPalette 会被 QSS 管辖控件的 repolish 吞掉。
    缓存保证 hover 动画里进度不变时不重复 setStyleSheet。
    """
    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    tb.add_tab("chat", "聊天")
    btn = tb._tabs["chat"]

    qss_calls = []
    real_qss = btn._label.setStyleSheet
    btn._label.setStyleSheet = lambda s: (qss_calls.append(s), real_qss(s))

    btn._active_t = 0.5
    btn._apply_label_color()
    assert len(qss_calls) == 1
    assert "color: rgb(" in qss_calls[0]
    btn._apply_label_color()  # 进度未变 → 命中缓存
    assert len(qss_calls) == 1
    btn._active_t = 0.9  # 量化档位变化 → 重新应用
    btn._apply_label_color()
    assert len(qss_calls) == 2


def test_mac_branch_hides_system_buttons(qtbot, container, monkeypatch):
    """mac 分支：隐藏三系统按钮，并为交通灯保留左侧留白"""
    monkeypatch.setattr(sys, "platform", "darwin")
    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    assert tb._is_mac is True
    assert tb.minBtn.isHidden() and tb.maxBtn.isHidden() and tb.closeBtn.isHidden()
    m = tb.layout().contentsMargins()
    assert m.left() >= CustomTitleBar.MAC_TRAFFIC_LIGHT_PAD


def test_title_bar_hover_signals_defined(qtbot, container):
    """标题栏声明侧栏/工作台 hover 信号"""
    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    # 信号存在且可连接
    got = []
    tb.sidebar_hover_changed.connect(got.append)
    tb.workbench_hover_changed.connect(got.append)
    tb._emit_sidebar_hover(True)
    tb._emit_workbench_hover(True)
    assert got == [True, True]


def test_sidebar_btn_hover_attribute(qtbot, container):
    """按钮开启 WA_Hover 以便接收 hover 事件"""
    from PyQt5.QtCore import Qt
    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    assert tb._sidebar_btn.testAttribute(Qt.WA_Hover) is True
    assert tb._workbench_btn.testAttribute(Qt.WA_Hover) is True


def test_reduce_motion_hover_and_active_land_final_value(qtbot, container, monkeypatch):
    """系统「减少动态效果」：hover / 选中直落终值，不得触碰不存在的动画 API

    回归（2026-10-16 崩溃）：_start 的 reduced-motion 分支曾调用
    QVariantAnimation 没有的 ``setValue``（正确 API 是 setStartValue /
    setEndValue + setCurrentTime），hover 一进就 AttributeError。
    """
    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", classmethod(lambda cls: False))

    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    tb.add_tab("chat", "聊天")
    btn = tb._tabs["chat"]

    btn.set_hover(True)  # enterEvent 路径
    assert btn._hover_t == 1.0
    assert btn._anim_hover.state() != btn._anim_hover.Running

    btn.set_hover(False)
    assert btn._hover_t == 0.0

    btn.set_active(False)
    assert btn._active_t == 0.0
    btn.set_active(True)
    assert btn._active_t == 1.0
    assert btn._anim_active.state() != btn._anim_active.Running

# ── 拖拽：SC_MOVE 模态循环重入短路 ──


def _make_left_button_move_event():
    """构造按住左键的 move 事件（标题栏中部）"""
    from PyQt5.QtCore import QEvent, QPoint, Qt
    from PyQt5.QtGui import QMouseEvent

    return QMouseEvent(
        QEvent.MouseMove, QPoint(100, 19), QPoint(1100, 600),
        Qt.LeftButton, Qt.LeftButton, Qt.NoModifier,
    )


def test_mouse_move_noop_while_system_move_active(qtbot, container, monkeypatch):
    """SC_MOVE 模态循环中的重入 move 必须静默短路，不得再次发起移动

    根因（2026-10-24）：SendMessageW 模态循环期间每次鼠标移动都会重入
    mouseMoveEvent → _start_system_move，守卫每条 warning → 拖拽热路径上
    数百条同步日志 IO → 窗口跟随卡顿（日志 3ms 内 9 条实证）。
    """
    from plugins.qt_frontend.widgets import custom_title_bar as ctb

    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    monkeypatch.setattr(ctb, "_system_move_active", True)
    calls = []
    monkeypatch.setattr(tb, "_start_system_move", lambda gp: calls.append(gp))

    tb.mouseMoveEvent(_make_left_button_move_event())
    assert calls == []


def test_mouse_move_starts_system_move_when_idle(qtbot, container, monkeypatch):
    """非拖拽中的按住左键 move 正常发起系统移动"""
    from plugins.qt_frontend.widgets import custom_title_bar as ctb

    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    monkeypatch.setattr(ctb, "_system_move_active", False)
    calls = []
    monkeypatch.setattr(tb, "_start_system_move", lambda gp: calls.append(gp))

    tb.mouseMoveEvent(_make_left_button_move_event())
    from PyQt5.QtWidgets import QApplication

    if QApplication.platformName() in {"offscreen", "minimal"}:
        assert calls == []
    else:
        assert len(calls) == 1


def test_top_row_drag_filter_covers_sidebar_project_and_branch_buttons(qapp):
    from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
    from PyQt5.QtGui import QMouseEvent
    from PyQt5.QtWidgets import QApplication, QHBoxLayout, QPushButton

    from plugins.qt_frontend.widgets.custom_title_bar import _TopRowDragFilter

    host = QWidget()
    bar = QWidget(host)
    bar.setFixedSize(300, 38)
    layout = QHBoxLayout(bar)
    buttons = {
        name: QPushButton(name, bar)
        for name in ("sidebar", "project", "branch")
    }
    for button in buttons.values():
        layout.addWidget(button)
    host.resize(320, 80)
    host.show()
    qapp.processEvents()

    filter_obj = _TopRowDragFilter(bar)
    filter_obj.install_tree(bar)
    buttons["sidebar"].setParent(host)
    buttons["sidebar"].setGeometry(0, 0, 52, 38)
    moves = []
    toggles = []
    bar._start_system_move = moves.append
    bar._toggle_max_state = lambda: toggles.append(True)
    clicks = []
    for name, button in buttons.items():
        button.clicked.connect(lambda _checked=False, key=name: clicks.append(key))

    try:
        button = buttons["sidebar"]
        center = button.rect().center()
        for kind, buttons_down in (
            (QEvent.MouseButtonPress, Qt.LeftButton),
            (QEvent.MouseButtonRelease, Qt.NoButton),
        ):
            click = QMouseEvent(
                kind,
                QPointF(center),
                QPointF(button.mapToGlobal(center)),
                Qt.LeftButton,
                buttons_down,
                Qt.NoModifier,
            )
            QApplication.sendEvent(button, click)
        assert clicks == ["sidebar"]
        clicks.clear()

        for drag_count, button in enumerate(buttons.values(), start=1):
            center = button.rect().center()
            press = QMouseEvent(
                QEvent.MouseButtonPress,
                QPointF(center),
                QPointF(button.mapToGlobal(center)),
                Qt.LeftButton,
                Qt.LeftButton,
                Qt.NoModifier,
            )
            QApplication.sendEvent(button, press)
            end = center + QPoint(QApplication.startDragDistance() + 2, 0)
            move = QMouseEvent(
                QEvent.MouseMove,
                QPointF(end),
                QPointF(button.mapToGlobal(end)),
                Qt.NoButton,
                Qt.LeftButton,
                Qt.NoModifier,
            )
            QApplication.sendEvent(button, move)
            release = QMouseEvent(
                QEvent.MouseButtonRelease,
                QPointF(end),
                QPointF(button.mapToGlobal(end)),
                Qt.LeftButton,
                Qt.NoButton,
                Qt.NoModifier,
            )
            QApplication.sendEvent(button, release)
            assert len(moves) == drag_count
        assert clicks == []
        assert len(moves) == len(buttons)

        button = buttons["branch"]
        point = button.rect().center()
        double = QMouseEvent(
            QEvent.MouseButtonDblClick,
            QPointF(point),
            QPointF(button.mapToGlobal(point)),
            Qt.LeftButton,
            Qt.LeftButton,
            Qt.NoModifier,
        )
        QApplication.sendEvent(button, double)
        assert toggles == [True]
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()


def test_titlebar_scrim_default_follows_theme_mode(qtbot, container, monkeypatch):
    """顶栏雾化遮罩：无主题 token 时按明暗取白 / 黑雾，alpha 过 AA 底线

    标题栏透明叠在壁纸上，浅色主题撞上深色壁纸时文字对比度会跌到 1:1；
    这层雾的中段 alpha 必须 ≥0.55，否则黑壁纸下仍不可读。
    """
    from plugins.qt_frontend.utils.design_tokens import Colors
    from plugins.qt_frontend.utils.theme_manager import theme_manager

    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    monkeypatch.setattr(Colors, "TITLEBAR_SCRIM", "")

    monkeypatch.setattr(theme_manager, "is_light_theme", lambda *a, **k: True)
    light = tb._scrim_base_color()
    assert light.red() > 240 and light.alphaF() >= 0.55

    monkeypatch.setattr(theme_manager, "is_light_theme", lambda *a, **k: False)
    dark = tb._scrim_base_color()
    assert dark.red() < 40 and dark.alphaF() >= 0.55


def test_titlebar_scrim_token_override(qtbot, container, monkeypatch):
    """主题 yaml 的 titlebar_scrim 覆盖生效（含 rgba 整数 alpha）"""
    from plugins.qt_frontend.utils.design_tokens import Colors

    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    monkeypatch.setattr(Colors, "TITLEBAR_SCRIM", "rgba(10, 20, 30, 200)")
    c = tb._scrim_base_color()
    assert (c.red(), c.green(), c.blue()) == (10, 20, 30)
    assert abs(c.alphaF() - 200 / 255) < 0.01


def test_titlebar_scrim_ignores_invalid_token(qtbot, container, monkeypatch):
    """写坏的主题值回退到明暗默认色，不能把整条顶栏刷成默认深灰"""
    from plugins.qt_frontend.utils.design_tokens import Colors
    from plugins.qt_frontend.utils.theme_manager import theme_manager

    tb = CustomTitleBar(container)
    qtbot.addWidget(tb)
    monkeypatch.setattr(Colors, "TITLEBAR_SCRIM", "not-a-color")
    monkeypatch.setattr(theme_manager, "is_light_theme", lambda *a, **k: True)
    c = tb._scrim_base_color()
    assert c.red() > 240

def test_titlebar_scrim_painted_in_sidebar_pages_mode(qtbot, container, monkeypatch):
    """主窗口雾层按平台分流：mac 只铺内容区段，win/linux 不画

    雾层的职责是给叠在壁纸上的标题栏文字抬对比度。mac 主窗的标题栏铺满
    整宽，但左段（侧栏上沿）只有系统交通灯和折叠钮：整宽铺雾会在侧栏卡片
    顶部压出一条比卡片更暗的色带（深色主题实测侧栏顶 (33,31,29) vs 其下
    (60,48,38)），所以只从内容区左缘起画。win/linux 主窗的标题栏被
    ``_sync_window_controls_geometry`` 收成右上角按钮窄条（30+36×3），里面
    没有任何文字，整条不画。
    """
    import plugins.qt_frontend.widgets.custom_title_bar as ctb_mod

    fills = []

    class _FakePainter:
        def __init__(self, target):
            pass

        def fillRect(self, rect, brush):
            fills.append((rect.x(), rect.y(), rect.width(), rect.height(), len(brush.stops())))

        def end(self):
            pass

    def paint_scrim(bar):
        with monkeypatch.context() as patch:
            patch.setattr(ctb_mod, "QPainter", _FakePainter)
            bar.paintEvent(None)

    # mac 主窗：尚未关联宿主 #tabFrame 时不铺雾（首帧不得在侧栏顶留黑带）
    mac_tb = CustomTitleBar(container, sidebar_pages=True)
    qtbot.addWidget(mac_tb)
    mac_tb._is_mac = True
    mac_tb.resize(800, CustomTitleBar.HEIGHT)
    paint_scrim(mac_tb)
    assert fills == []

    # mac 主窗：绑定内容区外框后，雾层从侧栏右缘起画，右侧底衬不变
    btn = mac_tb._sidebar_btn
    btn.move(CustomTitleBar.MAC_TRAFFIC_LIGHT_PAD, 5)
    frame = QWidget(container)
    frame.setGeometry(0, 0, 240, 600)
    container._tab_frame = frame
    paint_scrim(mac_tb)
    assert fills and fills[0][:4] == (240, 0, 800 - 240, CustomTitleBar.HEIGHT)
    assert fills[0][4] == len(CustomTitleBar.SCRIM_ALPHA_STOPS)

    # 侧栏收起：内容区左缘(50)退到折叠钮左侧，雾层须让过按钮，
    # 否则钮周围留一块暗底（1204 折叠态实拍）
    fills.clear()
    frame.setGeometry(0, 0, 50, 600)
    paint_scrim(mac_tb)
    assert fills and fills[0][:2] == (btn.x() + btn.width() + 8, 0)

    # win/linux 主窗：按钮窄条无文字，不画
    fills.clear()
    win_tb = CustomTitleBar(container, sidebar_pages=True)
    qtbot.addWidget(win_tb)
    win_tb._is_mac = False
    win_tb.resize(138, CustomTitleBar.HEIGHT)
    paint_scrim(win_tb)
    assert fills == [], "非 mac 主窗标题栏只剩窗口按钮，不应再铺雾层（按钮区会显暗带）"

    # 插件独立弹窗（minimal）无壁纸，保持不画，避免整条发灰
    fills.clear()
    minimal = CustomTitleBar(container, minimal=True)
    qtbot.addWidget(minimal)
    minimal.resize(800, CustomTitleBar.HEIGHT)
    paint_scrim(minimal)
    assert fills == []


def test_hover_color_written_to_qss(qtbot, monkeypatch):
    """hover 进度推动 label QSS 的 color 变化

    颜色与字体同走 QSS：label 由 QSS 管辖时，QPalette 会被父级/全局
    repolish 用 QSS 缓存 palette 重写（主题切换后颜色回退到旧值的根因）。
    """
    from plugins.qt_frontend.utils.design_tokens import Colors
    from plugins.qt_frontend.widgets.custom_title_bar import CustomTabButton

    # 固定一对不同颜色，避免测试主题下两个 token 恰好同色导致取色相等
    monkeypatch.setattr(Colors, "TEXT_SECONDARY", "#111111")
    monkeypatch.setattr(Colors, "TEXT_PRIMARY", "#eeeeee")

    btn = CustomTabButton("t", "标题")
    qtbot.addWidget(btn)
    qss_before = btn._label.styleSheet()

    for v in (0.25, 0.5, 0.75, 1.0):
        btn._on_hover_value(v)

    assert btn._label.styleSheet() != qss_before, "hover 进度必须推动文字颜色变化"
    assert "color: rgb(" in btn._label.styleSheet()
