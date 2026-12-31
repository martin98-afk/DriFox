"""用全部占位的实时几何核对多项目侧栏的可见行和上下缓冲。"""

from PyQt5.QtWidgets import QScrollArea, QWidget

from plugins.qt_frontend.widgets.workspace_tree import (
    KIND_PROJECT,
    KIND_SESSION,
    KIND_WIDGET,
    TreeNodeSpec,
    WorkspaceTree,
    _SESSION_ROW_HEIGHT,
)


def test_scrolled_rows_match_full_layout_after_resize_and_fold(qapp, qtbot):
    area = QScrollArea()
    qtbot.addWidget(area)
    area.setWidgetResizable(True)
    area.resize(310, 340)
    tree = WorkspaceTree()
    area.setWidget(tree)
    tab = QWidget()
    tab.setFixedHeight(31)
    specs = []
    for i in range(24):
        specs.append(TreeNodeSpec(f"p{i}", KIND_PROJECT, str(i), is_project=True, expanded_by_default=True))
        specs.extend(TreeNodeSpec(f"{i}/{j}", KIND_SESSION, str(j), indent=16) for j in range(1 + i % 7))
        if i == 12:
            specs.append(TreeNodeSpec("tab", KIND_WIDGET, "", indent=16, widget=tab))
    tree.rebuild(specs)
    area.show()
    qapp.processEvents()

    h = _SESSION_ROW_HEIGHT
    bar = area.verticalScrollBar()
    viewport = area.viewport()
    assert bar is not None and viewport is not None

    def compare(offset):
        bar.setValue(offset)
        qapp.processEvents()
        top = -tree.y() - 2 * h
        bottom = -tree.y() + viewport.height() + 2 * h
        expected = {}
        for spacer, items in tree._spans:
            rect = spacer.geometry()
            for j, spec in enumerate(items):
                y = rect.y() + j * h
                if y < bottom and y + h > top:
                    expected[spec.key] = (rect.x(), y, rect.width(), h)
        assert {k: row.geometry().getRect() for k, row in tree._rows.items()} == expected

    for offset in (0, 1, 2 * h, 22 * h - 1, 22 * h, 22 * h + 1, bar.maximum(), tab.y()):
        compare(offset)
    area.resize(485, 420)
    tab.setFixedHeight(160)
    qapp.processEvents()
    compare(tab.y() + 80)
    tree._on_header_toggled("p12")
    qapp.processEvents()
    assert tab.isHidden()
    compare(bar.maximum() // 2)
    tree._on_header_toggled("p12")
    qapp.processEvents()
    compare(bar.maximum())


def test_only_moving_arrows_check_motion_on_rebuild(qapp, qtbot, monkeypatch):
    from PyQt5.QtCore import QPropertyAnimation

    from plugins.qt_frontend.utils.design_tokens import Animations

    tree = WorkspaceTree()
    qtbot.addWidget(tree)
    specs = []
    for i in range(12):
        specs.append(TreeNodeSpec(f"p{i}", KIND_PROJECT, str(i), is_project=True, expanded_by_default=True))
        specs.append(TreeNodeSpec(f"s{i}", KIND_SESSION, str(i), indent=16))
    tree.rebuild(specs)
    tree.show()
    qapp.processEvents()
    calls = []
    monkeypatch.setattr(Animations, "motion_enabled", lambda: calls.append(1) or True)
    tree.rebuild(specs)
    assert not calls

    arrow = tree._headers["p0"]._arrow
    tree._on_header_toggled("p0")
    assert arrow._anim.state() == QPropertyAnimation.Running
    # 首帧前反向，角度仍等于展开终点，必须取消旧动画。
    tree._on_header_toggled("p0")
    assert arrow._anim.state() == QPropertyAnimation.Stopped
    assert arrow.get_angle() == 90.0

    tree._on_header_toggled("p0")
    arrow._anim.setCurrentTime(arrow._anim.duration() // 3)
    current = arrow.get_angle()
    assert 0 < current < 90
    tree._on_header_toggled("p0")
    assert arrow._anim.startValue() == current
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    tree.rebuild(specs)
    assert arrow._anim.state() == QPropertyAnimation.Stopped
    assert arrow.get_angle() == 90.0
    assert tree._rows["s0"].isVisible()
