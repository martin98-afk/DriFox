"""两种用量浮层的首帧、控件复用和进度过渡。"""

from PyQt5.QtCore import QAbstractAnimation, QPoint, QRect, Qt
from PyQt5.QtGui import QColor

from plugins.qt_frontend.utils.motion import Animations
from plugins.qt_frontend.widgets.coding_plan_ring import CodingPlanRing
from plugins.qt_frontend.widgets.context_usage_ring import ContextUsageRing
from plugins.qt_frontend.widgets.context_usage_tooltip import _UsageRow
from plugins.qt_frontend.widgets.usage_feedback import UsageBar


def test_usage_bar_reverses_at_visible_boundary_and_stops(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    bar = UsageBar(None)
    qtbot.addWidget(bar)
    bar.resize(256, 8)
    blue, red = QColor("#2468df"), QColor("#ff1122")
    bar.set_segments([(0.1, blue)])
    bar.show()
    bar.set_segments([(0.96, red)])
    assert bar._motion.state() == QAbstractAnimation.State.Running
    bar._motion.setCurrentTime(bar._motion.duration() // 3)
    (current,) = list(bar._shown)
    assert 0.1 < current < 0.96
    bar.set_segments([(0.2, blue)])
    assert bar._shown == (current,)
    bar._motion.setCurrentTime(bar._motion.duration())
    assert bar._shown == (0.2,)
    bar.set_segments([(0.9, red)])
    bar.hide()
    assert bar._motion.state() == QAbstractAnimation.State.Stopped
    assert bar._shown == (0.9,)
    bar.show()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    bar.set_segments([(0.4, blue)])
    assert bar._shown == (0.4,) and bar._motion.state() == QAbstractAnimation.State.Stopped
    bar.set_segments([(0.25, blue), (0.75, red)])
    image = bar.grab().toImage()
    assert image.pixelColor(image.width() // 8, 3) == blue
    assert image.pixelColor(image.width() // 2, 3) == red


def test_plan_percentages_do_not_cover_progress_or_reset(qtbot, qapp):
    ring = CodingPlanRing()
    qtbot.addWidget(ring)
    ring.set_usage(rolling={"percent": 1}, weekly={"percent": 100, "reset_sec": 89000}, monthly={"percent": 75})
    assert ring._tooltip_obj is None
    ring._show_tooltip()
    tip = ring._tooltip
    qtbot.addWidget(tip)
    first = tip.geometry()
    qapp.processEvents()
    assert tip.geometry() == first
    assert "100%" in ring.accessibleDescription()
    edges = []
    for (_, _, reset, bar), label in zip(tip._layer_rows, tip._percent_labels):
        assert label.geometry().right() <= bar.geometry().right()
        assert label.geometry().left() > reset.geometry().right()
        assert label.geometry().bottom() < bar.geometry().top()
        assert label.fontMetrics().horizontalAdvance(label.text()) <= label.width()
        edges.append(label.mapTo(tip, QPoint(label.width(), 0)).x())
    assert len(set(edges)) == 1
    ring.leaveEvent(None)
    assert ring._hide_timer.isActive()
    ring.enterEvent(None)
    assert not ring._hide_timer.isActive() and tip.isVisible()
    ring.clear()
    assert not tip.isVisible() and not ring.accessibleDescription()


def test_usage_rings_have_same_outer_extent(qtbot):
    context, plan = ContextUsageRing(), CodingPlanRing()
    for ring in (context, plan):
        qtbot.addWidget(ring)
        ring.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    plan.set_usage(rolling={"percent": 50}, weekly={"percent": 60}, monthly={"percent": 75})
    assert context.size() == plan.size()

    def bounds(ring):
        image = ring.grab().toImage()
        xs = [x for x in range(image.width()) if image.pixelColor(x, image.height() // 2).alpha()]
        return min(xs), max(xs)

    assert bounds(context) == bounds(plan)
    context.set_usage(50, 500, 1000)
    assert bounds(context) == bounds(plan)


def test_cache_water_moves_only_while_visible_and_enabled(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    ring = ContextUsageRing()
    qtbot.addWidget(ring)
    ring.show()
    ring.set_usage(20, 200, 1000)

    def water():
        return ring.grab(QRect(6, 6, 10, 10)).toImage()

    empty = water()
    ring.set_cache_stats(hit_rate=0.6)
    first = water()
    qtbot.waitUntil(lambda: water() != first, timeout=1000)
    ring.hide()
    assert not ring._wave_timer.isActive()
    ring.show()
    assert ring._wave_timer.isActive()
    ring.set_cache_stats()
    assert not ring._wave_timer.isActive()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    ring.set_cache_stats(hit_rate=0.6)
    assert not ring._wave_timer.isActive()
    assert water() != empty


def test_jade_light_moves_inside_full_ball_without_touching_outer_ring(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    ring = ContextUsageRing()
    qtbot.addWidget(ring)
    ring.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    ring.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    ring.set_usage(38, 380, 1000)
    ring.show()
    empty = ring.grab().toImage()
    for rate in (0.95, 0.98, 1.0):
        ring.set_cache_stats(hit_rate=rate)
        for _ in range(24):
            ring._step_water()
        first = ring.grab().toImage()
        for _ in range(12):
            ring._step_water()
        last = ring.grab().toImage()
        dpr = last.devicePixelRatio()
        moving = 0
        for y in range(last.height()):
            for x in range(last.width()):
                radius = ((x + 0.5) / dpr - 13) ** 2 + ((y + 0.5) / dpr - 13) ** 2
                if radius >= 9**2:
                    assert empty.pixel(x, y) == first.pixel(x, y) == last.pixel(x, y)
                if radius < 6**2:
                    moving += abs(first.pixelColor(x, y).green() - last.pixelColor(x, y).green()) >= 8
        assert moving >= 8 * dpr**2
    ring.set_cache_stats(hit_rate=0.02)
    assert ring._wave_timer.isActive()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    ring.set_cache_stats(hit_rate=1.0)
    assert not ring._wave_timer.isActive() and ring._water_level == 1.0
    assert ring.grab().toImage() != empty


def test_context_details_open_without_hover_and_reset(qtbot):
    ring = ContextUsageRing()
    qtbot.addWidget(ring)
    ring.show()
    ring.set_cache_stats()
    assert ring._tooltip_obj is None
    qtbot.mouseClick(ring, Qt.MouseButton.LeftButton)
    tip = ring._tooltip
    qtbot.addWidget(tip)
    assert tip.isVisible() and tip._pct.text() == "—"
    assert not ring._tooltip_timer.isActive()
    ring.set_usage(12, 120, 1000)
    assert tip._pct.text() == "12%"
    qtbot.keyClick(ring, Qt.Key.Key_Escape)
    assert not tip.isVisible()
    for key in (Qt.Key.Key_Return, Qt.Key.Key_Space):
        qtbot.keyClick(ring, key)
        assert tip.isVisible()
        qtbot.keyClick(ring, Qt.Key.Key_Escape)
        assert not tip.isVisible()
    ring.set_cache_stats(hit_rate=0.8, requests=1)
    ring.set_usage(0, 0, 0)
    ring.set_cache_stats()
    qtbot.keyClick(ring, Qt.Key.Key_Return)
    assert tip._pct.text() == "—" and "开始对话" in tip._usage.text()
    assert "0 / 0" not in ring.accessibleDescription()
    ring.hide()
    assert not tip.isVisible()


def _first_row(layout) -> _UsageRow:
    item = layout.itemAt(0)
    assert item is not None
    row = item.widget()
    assert isinstance(row, _UsageRow)
    return row


def test_large_context_ring_keeps_subpercent_changes_while_tip_is_open(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    ring = ContextUsageRing()
    qtbot.addWidget(ring)
    ring.show()
    ring.set_usage(2, 21542, 950000)
    ring._show_tooltip()
    tip = ring._tooltip
    qtbot.addWidget(tip)
    assert tip._pct.text() == "2.27%"
    first = ring._shown_percent
    ring.set_usage(2, 23000, 950000)
    assert first < ring._shown_percent < 3
    assert tip._pct.text() == "2.42%" and "23,000" in tip._usage.text()
    ring.set_usage(0, 1200, 950000)
    assert ring._shown_percent > 0 and tip._pct.text() == "0.13%"


def test_context_updates_reuse_rows_and_stay_on_screen(qtbot, qapp):
    ring = ContextUsageRing()
    qtbot.addWidget(ring)
    screen = ring.screen()
    assert screen is not None
    bounds = screen.availableGeometry()
    ring.move(bounds.right() - 42, bounds.bottom() - 45)
    ring.show()
    rows = [{"label": "正文", "tokens": 100, "color": "#0465e9"}]
    ring.set_usage(10, 100, 1000, {}, 100, 0, rows)
    ring._show_tooltip()
    tip = ring._tooltip
    qtbot.addWidget(tip)
    first = tip.geometry()
    qapp.processEvents()
    assert tip.geometry() == first
    layout = tip._legend_layout
    row = _first_row(layout)
    rows = [dict(rows[0], tokens=150), {"label": "工具", "tokens": 50, "color": "#259464"}]
    ring.set_usage(20, 200, 1000, {"active": True}, 170, 30, rows)
    qapp.processEvents()
    assert row is _first_row(layout)
    assert row.value.text() == "150" and row.pct.text() == "75%"
    assert bounds.contains(tip.geometry())
    assert not tip.geometry().intersects(QRect(ring.mapToGlobal(QPoint()), ring.size()))
    ring.set_usage(10, 100, 1000, {}, 100, 0, rows[:1])
    assert layout.count() == 1 and not tip._compact_wrap.isVisible()
    ring.hide()
    assert not tip.isVisible()


def test_visible_usage_tip_updates_color_and_shrinks_before_next_frame(qtbot, qapp, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    ring = ContextUsageRing()
    qtbot.addWidget(ring)
    ring.show()
    rows = [{"label": f"类型 {i}", "tokens": 50, "color": "#3988dd"} for i in range(8)]
    ring.set_usage(40, 400, 1000, {"active": True}, 340, 60, rows, 100)
    ring._show_tooltip()
    tip = ring._tooltip
    qtbot.addWidget(tip)
    qapp.processEvents()
    row = _first_row(tip._legend_layout)
    first = row.swatch.styleSheet()
    height = tip.height()
    ring.set_usage(10, 100, 1000, {}, 100, 0, [dict(rows[0], tokens=100, color="#678123")])
    assert row.swatch.styleSheet() != first
    assert "#678123" in row.swatch.styleSheet() and row.value.text() == "100"
    assert tip.height() < height
    geometry = tip.geometry()
    qapp.processEvents()
    assert tip.geometry() == geometry
    ring.hide()
