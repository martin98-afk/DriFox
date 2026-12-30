# -*- coding: utf-8 -*-
"""运行状态圆点覆盖层：预渲染帧、低帧播放、JS 上报解析与页面挂载。"""

from __future__ import annotations

import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest

@pytest.fixture()
def overlay_mod():
    return importlib.import_module("plugins.history-manager.ui.run_state_overlay")

@pytest.fixture()
def web_mod():
    return importlib.import_module("plugins.history-manager.ui.history_web_page")

def test_waiting_frames_pre_rendered_orange_breathing(overlay_mod):
    """等待回答帧：一次预渲染 48 帧，橙色、首相位最亮、半周期最暗且带缩放。"""
    frames = overlay_mod._frames("waiting", 1.0)
    assert len(frames) == overlay_mod._FRAME_COUNT
    assert overlay_mod._frames("waiting", 1.0) is frames  # 命中缓存，不重复渲染

    first = frames[0].toImage()
    middle = frames[len(frames) // 2].toImage()
    assert (first.width(), first.height()) == (14, 14)
    head = first.pixelColor(7, 7)
    dim = middle.pixelColor(7, 7)
    assert (head.red(), head.green(), head.blue()) == (245, 158, 11)
    assert head.alpha() == 255
    assert dim.alpha() < 100  # 半周期 alpha ≈ 64
    # 缩放呼吸：中间相位缩小，角落像素不透明覆盖面积变小
    assert first.constBits() != middle.constBits()

def test_running_frames_use_theme_ring(overlay_mod):
    """运行中帧：旋转环同样预渲染 48 帧，环上有非透明像素且帧间有变化。"""
    frames = overlay_mod._frames("running", 1.0)
    assert len(frames) == overlay_mod._FRAME_COUNT
    first = frames[0].toImage()
    last_half = frames[len(frames) // 4].toImage()
    # 圆环边缘（顶部）有像素；亮弧位置随相位旋转
    assert first.pixelColor(7, 1).alpha() > 0
    assert first.constBits() != last_half.constBits()

def test_overlay_parses_items_and_runs_low_fps_timer(overlay_mod, qapp, monkeypatch):
    monkeypatch.setattr(overlay_mod, "_motion_enabled", lambda: True)
    overlay = overlay_mod.RunStateOverlay()
    overlay.show()
    try:
        overlay.set_items(
            [
                {"kind": "waiting", "x": 10, "y": 20.5, "w": 14, "h": 14},
                {"kind": "running", "x": 5, "y": 3, "w": 14, "h": 14},
                {"kind": "error", "x": 0, "y": 0, "w": 14, "h": 14},
                {"kind": "waiting", "x": 0, "y": 0, "w": 0, "h": 14},
                "junk",
            ]
        )
        assert [kind for kind, _ in overlay._items] == ["waiting", "running"]
        # 低频播放：8fps（整窗重绘开销大，不能回到 30fps）
        assert overlay._timer.isActive()
        assert overlay._timer.interval() == overlay_mod._ANIM_INTERVAL_MS
        assert overlay._timer.interval() >= 100
        overlay.clear()
        assert overlay._items == []
        assert not overlay._timer.isActive()
    finally:
        overlay.hide()
        overlay.deleteLater()

def test_overlay_pause_resume_keeps_items(overlay_mod, qapp, monkeypatch):
    """宿主隐藏暂停、不丢坐标；回显 resume 继续放（仅强制 JS 重同步刷新坐标）。"""
    monkeypatch.setattr(overlay_mod, "_motion_enabled", lambda: True)
    overlay = overlay_mod.RunStateOverlay()
    overlay.show()
    try:
        overlay.set_items([{"kind": "waiting", "x": 4, "y": 4, "w": 14, "h": 14}])
        assert overlay._timer.isActive()
        overlay.pause()
        assert not overlay._timer.isActive()
        assert len(overlay._items) == 1
        overlay.resume()
        assert overlay._timer.isActive()
    finally:
        overlay.hide()
        overlay.deleteLater()


def test_update_combines_visible_dots_and_restores_static_phase(overlay_mod, qtbot, monkeypatch):
    from PyQt5.QtCore import QPoint, Qt
    from PyQt5.QtGui import QRegion

    monkeypatch.setattr(overlay_mod, "_motion_enabled", lambda: True)
    app = SimpleNamespace(applicationState=lambda: Qt.ApplicationActive)
    monkeypatch.setattr(overlay_mod, "QApplication", app)
    overlay = overlay_mod.RunStateOverlay()
    qtbot.addWidget(overlay)
    overlay.resize(300, 160)
    overlay.show()
    calls = []
    monkeypatch.setattr(overlay, "update", lambda region: calls.append(QRegion(region)))
    items = [
        {"kind": "waiting", "x": 20, "y": 12, "w": 14, "h": 14},
        {"kind": "running", "right": 20, "y": 100, "w": 11, "h": 11},
    ]
    clip = {"x": 0, "y": 20, "right": 2, "h": 120}
    overlay.set_items(items, clip)
    calls.clear()
    overlay._advance()
    assert len(calls) == 1
    assert calls[0].contains(QPoint(27, 21)) and calls[0].contains(QPoint(274, 105))
    assert not calls[0].contains(QPoint(27, 17)) and not calls[0].contains(QPoint(150, 50))
    calls.clear()
    overlay.resize(360, 160)
    assert len(calls) == 1
    assert calls[0].contains(QPoint(274, 105)) and calls[0].contains(QPoint(334, 105))
    calls.clear()
    overlay._advance()
    assert len(calls) == 1 and not calls[0].contains(QPoint(274, 105))
    # 分隔条拖到最窄再恢复，全部点都被裁掉时暂停，重新可见时继续。
    overlay.resize(10, 160)
    assert not overlay._timer.isActive()
    overlay.resize(360, 160)
    assert overlay._timer.isActive()
    # 减弱动效时必须亮起静态橙点，不能停在最暗的呼吸帧。
    overlay._phase = overlay_mod._FRAME_COUNT // 2
    monkeypatch.setattr(overlay_mod, "_motion_enabled", lambda: False)
    overlay.refresh_theme()
    assert overlay._phase == 0 and not overlay._timer.isActive()
    overlay.clear()
    assert calls[-1].contains(QPoint(334, 105))


def test_overlay_paint_draws_pre_rendered_dot(overlay_mod, qapp, monkeypatch):
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QImage

    monkeypatch.setattr(overlay_mod, "_motion_enabled", lambda: True)
    overlay = overlay_mod.RunStateOverlay()
    overlay.resize(80, 60)
    overlay.show()
    try:
        overlay.set_items([{"kind": "waiting", "x": 20, "y": 20, "w": 14, "h": 14}])
        image = QImage(80, 60, QImage.Format_ARGB32)
        image.fill(Qt.transparent)
        overlay.render(image)
        color = image.pixelColor(27, 27)
        assert color.alpha() == 255
        assert (color.red(), color.green(), color.blue()) == (245, 158, 11)
        # 圆点区域外保持透明
        assert image.pixelColor(2, 2).alpha() == 0
    finally:
        overlay.hide()
        overlay.deleteLater()

def test_project_ring_rotates_inside_small_badge_alongside_session(overlay_mod, qtbot):
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QImage

    overlay = overlay_mod.RunStateOverlay()
    qtbot.addWidget(overlay)
    overlay.resize(60, 32)
    overlay.set_items([
        {"kind": "running", "right": 12, "y": 4, "w": 11, "h": 11},
        {"kind": "running", "right": 12, "y": 17, "w": 14, "h": 14},
    ])

    def render(phase):
        overlay._phase = phase
        image = QImage(60, 32, QImage.Format_ARGB32)
        image.fill(Qt.transparent)
        overlay.render(image)
        return image

    first = render(0)
    assert first.pixelColor(47, 9).alpha() > 0
    assert first.pixelColor(49, 9).alpha() == 0  # 不覆盖右侧计数
    assert first.pixelColor(34, 24).alpha() > 0  # 会话环仍为 14px
    quarter = render(overlay_mod._FRAME_COUNT // 4)
    assert first.copy(37, 4, 11, 11) != quarter.copy(37, 4, 11, 11)


def test_overlay_clips_paint_to_scroll_viewport(overlay_mod, qapp, monkeypatch):
    """圆点部分滚出滚动容器时，覆盖层只画裁剪框内部分，不压到页脚。"""
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QImage

    monkeypatch.setattr(overlay_mod, "_motion_enabled", lambda: True)
    overlay = overlay_mod.RunStateOverlay()
    overlay.resize(80, 80)
    overlay.show()
    try:
        overlay.set_items(
            [{"kind": "waiting", "x": 20, "y": 50, "w": 14, "h": 14}],
            {"x": 0, "y": 0, "w": 80, "h": 56},
        )
        image = QImage(80, 80, QImage.Format_ARGB32)
        image.fill(Qt.transparent)
        overlay.render(image)
        assert image.pixelColor(27, 53).alpha() > 0
        assert image.pixelColor(27, 60).alpha() == 0
        # 放开裁剪后同一点有像素：确认是裁剪生效而非圆点未画
        overlay.set_items(
            [{"kind": "waiting", "x": 20, "y": 50, "w": 14, "h": 14}],
            {"x": 0, "y": 0, "w": 80, "h": 80},
        )
        overlay.render(image)
        assert image.pixelColor(27, 60).alpha() > 0
    finally:
        overlay.hide()
        overlay.deleteLater()

def test_resize_anchors_only_right_column_and_keeps_clip_in_sync(overlay_mod, qtbot):
    overlay = overlay_mod.RunStateOverlay()
    qtbot.addWidget(overlay)
    overlay.resize(320, 100)
    overlay.show()
    items = [
        {"kind": "running", "right": 18.5, "y": 5, "w": 14, "h": 14},
        {"kind": "waiting", "x": 42, "y": 32, "w": 14, "h": 14},
    ]
    clip = {"x": 6, "y": 0, "right": 2, "h": 64}
    overlay.set_items(items, clip)
    for width in (410, 208, 344):
        overlay.resize(width, 100)
        assert overlay._items[0][1].right() == width - 18.5
        assert overlay._items[1][1].left() == 42
        assert overlay._clip.right() == width - 2
        # 延迟到达的同一批坐标不能撤销本地跟随。
        overlay.set_items(items, clip)
        assert overlay._items[0][1].right() == width - 18.5
    overlay.clear()
    overlay.resize(400, 100)
    assert not overlay._items and overlay._clip is None


def test_rpc_run_state_rects_forwards_to_overlay(web_mod):
    seen = []
    clip = {"x": 0, "y": 40, "w": 200, "h": 300}
    page = SimpleNamespace(
        _run_state_overlay=SimpleNamespace(
            set_items=lambda items, clip=None: seen.append((items, clip))
        ),
        _result=lambda ok: {"ok": bool(ok)},
    )
    items = [{"kind": "waiting", "x": 1, "y": 2, "w": 14, "h": 14}]
    result = web_mod.HistoryPage.rpc_run_state_rects(page, items, clip)
    assert result == {"ok": True}
    assert seen and seen[0][0][0]["kind"] == "waiting"
    assert seen[0][1] == clip

def test_css_js_wire_overlay_and_drop_web_animations():
    """Web 侧不再跑无限动画；等待回答固定橙色；JS 上报 run_state_rects。"""
    ui_dir = Path(__file__).resolve().parents[2] / "plugins" / "history-manager" / "ui"
    css = (ui_dir / "view.css").read_text(encoding="utf-8")
    assert "run-state-spin" not in css
    assert "run-state-pulse" not in css
    assert ".tree-body .run-state.waiting { background: #f59e0b; }" in css
    assert "html.run-state-overlay .tree-body .run-state.waiting" in css
    assert "run-state-scrolling" in css
    js = (ui_dir / "view.js").read_text(encoding="utf-8")
    assert "run_state_rects" in js
    assert "run-state-overlay" in js
    assert "beginRunStateScroll" in js
    assert "run-state-scrolling" in js
    assert "pointerover" in js
    assert "__drifoxResyncRunState" in js

    # 上报圆点时带滚动容器裁剪框，覆盖层不越过 host 画到页头/页脚
    assert "host.getBoundingClientRect()" in js
    assert "clip:" in js


def test_recent_section_default_limit_and_expand_more():
    """「最近」默认显示 10 条，超出部分由「展开更多」逐页追加（可收起）。"""
    ui_dir = Path(__file__).resolve().parents[2] / "plugins" / "history-manager" / "ui"
    js = (ui_dir / "view.js").read_text(encoding="utf-8")
    js += (ui_dir / "tree.js").read_text(encoding="utf-8")
    assert "const RECENT_LIMIT = 10;" in js
    assert "const RECENT_STEP = 10;" in js
    assert "let recentLimit = RECENT_LIMIT;" in js
    assert "const limit = Math.max(RECENT_LIMIT, recentLimit);" in js
    assert "if (total > RECENT_LIMIT) {" in js
    assert "count: visible.length, step: RECENT_STEP});" in js
    assert "recentLimit = item.full ? RECENT_LIMIT : item.count + (item.step || RECENT_STEP);" in js


def test_row_motion_only_on_fold_toggle():
    """折叠和展开更多统一按组裁切；普通新增会话不做高度动画或透明度淡入。
    高度过渡期间回退 Web 静态点，结束后重报坐标。"""
    ui_dir = Path(__file__).resolve().parents[2] / "plugins" / "history-manager" / "ui"
    css = (ui_dir / "view.css").read_text(encoding="utf-8")
    assert "tree-row-reveal" not in css
    assert "list-item.entering" not in css
    assert "tree-row-expand" not in css and ".list-item.expanding" not in css
    assert "#root .tree-body:not(.list-virtual) .list-item[data-folding]" in css
    assert ".list-item[data-folding]" in css and "height: var(--fold-height)" in css
    assert "html.run-state-overlay .tree-body.run-state-animating .run-state.running" in css
    js = (ui_dir / "view.js").read_text(encoding="utf-8")
    assert "ROW_ANIM_MS" in js
    assert "beginRunStateAnimate" in js
    assert "run-state-animating" in js
    assert "run-state-scrolling" in js
    assert "entering" not in js
    assert "if (more) animateMore(" in js and "clipFoldRows('page')" in js
    assert "if (!list.isVirtual() && folds.size) beginRunStateAnimate()" in js
    assert "folds.get(key)?.value" in js and "requestAnimationFrame(stepFolds)" in js
    assert "item.expanding" not in js
