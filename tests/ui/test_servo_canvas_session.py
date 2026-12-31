"""完整聊天主窗口中的长会话滚动和流式输出，显式启用后运行。"""

import json
import os
from pathlib import Path
import statistics
import time

import psutil
import pytest

from tests.perf.test_servo_shared_canvas import MEMORY_METRIC, canvas_platform, cpu_ms, footprint_mb, p95
from tests.ui.test_scroll_stability import _wheel


@pytest.fixture(autouse=True)
def variable_heights(monkeypatch):
    """可选的非等高历史。沿用同一主窗口和事件序列，避免只命中同尺寸交接。"""
    if not os.getenv("DRIFOX_CANVAS_MIX"):
        return
    from tests.ui import test_scroll_stability as stability

    make = stability._make_messages

    def mixed(rounds, long_text):
        messages = make(rounds, long_text)
        for index, message in enumerate(messages[1::2]):
            heading, _, text = message["content"].partition("\n\n")
            length = (5, 12, 8, 15, 11, 6, 14)[index % 7]
            message["content"] = heading + "\n\n" + (text * 2)[: len(text) * length // 12]
        return messages

    monkeypatch.setattr(stability, "_make_messages", mixed)


@pytest.fixture
def chat(ui_app, qtbot, variable_heights, monkeypatch):
    from tests.ui import test_scroll_stability as stability

    mw = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    stability._reset_to_empty_session(mw)
    session = stability._seed_history(mw, stability._make_messages(50, True), "scroll-stability")
    early = os.getenv("DRIFOX_CANVAS_SETTLE_MS") == "0"
    launch_ms = min(15000, max(0, int(os.getenv("DRIFOX_TEST_LAUNCH_MS", "0"))))
    if os.name == "posix" and (launch_ms or os.getenv("DRIFOX_TEST_SLOW_LAUNCH") == "1"):
        from plugins.qt_frontend.widgets.servo_view import _ChatServoProcess

        launch = _ChatServoProcess.start
        def delayed(process, exe, args):
            return launch(process, "/bin/sh", [
                "-c", 'sleep "$1"; shift; exec "$@"', "servo", str((launch_ms or 1800) / 1000), exe, *args,
            ])
        monkeypatch.setattr(_ChatServoProcess, "start", delayed)
    parent = psutil.Process()
    # 切换前不知道哪一个子进程会接管正文，按进程标识和创建时刻保存起点。
    memory_before = {}
    before = {}
    for process in (parent, *parent.children()):
        try:
            memory_before[process.pid, process.create_time()] = footprint_mb(process.pid)
            before[process.pid] = cpu_ms(process)
        except (psutil.NoSuchProcess, ProcessLookupError):
            continue
    started = time.perf_counter()
    try:
        mw._switch_to_session_by_id(session)
        bar = mw.chat_scroll_area.verticalScrollBar()
        # 零等待组在首屏放行后直接发输入，不能再等虚拟滚动的防抖定时器结束。
        qtbot.waitUntil(lambda: (
            not mw._loading_session and not mw._history_first_paint_gate().is_waiting
            and bar.value() == bar.maximum() > 1000
            and (early or (not mw._virtual_scroll_timer.isActive() and not mw._scroll_sync_timer.isActive()))
        ), timeout=10000)
        mw._canvas_measurement = (before, started, memory_before)
        yield mw
    finally:
        mw.__dict__.pop("_canvas_measurement", None)
        stability._reset_to_empty_session(mw)


@pytest.mark.ui
@pytest.mark.skipif(not canvas_platform() or not os.getenv("DRIFOX_CANVAS_SESSION"), reason="显式运行主窗口基准")
def test_long_chat_scroll_stream(chat, qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    enabled = os.environ.get("DRIFOX_SERVO_SHARED_CANVAS", "1") != "0"
    body = chat.chat_scroll_area.widget()
    bar = chat.chat_scroll_area.verticalScrollBar()

    def visible_viewers():
        return [v for v in body.findChildren(CodeWebViewer) if v._is_js_ready and not v.visibleRegion().isEmpty()]

    qtbot.waitUntil(lambda: bool(visible_viewers()), timeout=10000)
    view = visible_viewers()[-1]
    assert view._shared_canvas == enabled
    if os.getenv("DRIFOX_ASSERT_ADAPTIVE") == "1":
        assert view.__dict__.get("_adaptive_rows")
    if os.getenv("DRIFOX_ASSERT_SCENE") == "1":
        assert view._scene_rows and view._frame_notice_requested
    if os.getenv("DRIFOX_ASSERT_SESSION_ROWS") == "1":
        assert view._session_rows and body._session_rows
    if os.getenv("DRIFOX_ASSERT_COMPACT_LINES") == "1":
        assert view._compact_lines and body._compact_lines
    host = psutil.Process(int(view._process.processId()))
    assert Path(host.exe()).samefile(servo_host_path())
    processes = (host, psutil.Process())
    before, started, memory_before = chat._canvas_measurement
    opening_base = [round(memory_before.get((p.pid, p.create_time()), 0), 2) for p in processes]
    prep_before = [before.get(p.pid, 0) for p in processes]
    settle_ms = max(0, int(os.getenv("DRIFOX_CANVAS_SETTLE_MS", "500")))
    if settle_ms:
        qtbot.wait(settle_ms)

    def usage():
        return [cpu_ms(p) for p in processes]

    def footprint():
        return [round(footprint_mb(p.pid), 2) for p in processes]

    def elapsed(start):
        return [b - a for a, b in zip(start, usage())]

    def run_wheel():
        from plugins.qt_frontend.widgets.message_card import MessageCard

        memory, gaps, offsets = [], [], []
        created = {"outbound": {}, "return": {}}
        direction = "outbound"
        create = MessageCard.__init__

        def count_card(widget, role, *args, **kwargs):
            counts = created[direction]
            counts[role] = counts.get(role, 0) + 1
            create(widget, role, *args, **kwargs)

        monkeypatch.setattr(MessageCard, "__init__", count_card)
        placeholder_ticks = 0
        cover_ticks = 0
        from plugins.qt_frontend.widgets.history_span import HistoryCardCover, HistorySpan
        from PyQt5.QtCore import QPoint, QRect
        from PyQt5.QtGui import QColor, QImage, QPainter

        from plugins.qt_frontend.utils.design_tokens import Colors

        viewport = chat.chat_scroll_area.viewport()
        probe = os.getenv("DRIFOX_CANVAS_INK")
        samples = empty = blank_ticks = 0
        comparisons = []
        checked_scenes = set()
        exposed_scenes = set()
        session_checks = {}
        waiting_steps = []
        visible_samples = visible_blank = 0
        waiting_pixels = 0
        shifts = []

        def anchors():
            positions = {}
            for i, batch in enumerate(chat._batch_cards):
                if not batch or batch[0].role != "assistant":
                    continue
                card = batch[0]
                viewer = card.viewer
                if viewer is None or viewer._image.isNull() or viewer.visibleRegion().isEmpty():
                    continue
                if viewer.page().__dict__.get("_history_cover") is not None:
                    continue
                positions[i] = (id(card), viewer.height(), viewer.mapTo(viewport, QPoint()).y())
            return positions

        if probe == "all" and os.getenv("DRIFOX_CANVAS_TIMELINE"):
            accept = CodeWebViewer._accept_geometry_report
            present = CodeWebViewer._present_frame
            sent, measured = {}, set()
            recv = CodeWebViewer._dispatch

            def clock_read(viewer, event):
                text = event.get("text", "")
                if event.get("event") == "console" and "pywebview_batch_clock:" in text:
                    values = json.loads(text.split("pywebview_batch_clock:")[1])
                    values.append(round(time.time() * 1000))
                    print("时钟", viewer._view_id, *(b - a for a, b in zip(values, values[1:])))
                    return
                recv(viewer, event)

            monkeypatch.setattr(CodeWebViewer, "_dispatch", clock_read)

            def geometry(viewer, parts):
                key = viewer._view_id, int(parts[7]) if len(parts) >= 8 else -1
                valid = accept(viewer, parts)
                if key in sent and key not in measured and int(parts[4]) > 0:
                    measured.add(key)
                    print("落高", *key, round((time.perf_counter() - sent[key]) * 1000), int(valid))
                return valid

            def received(viewer, *args, **kwargs):
                key = viewer._view_id, viewer._geometry_epoch
                present(viewer, *args, **kwargs)
                if key in sent and viewer.__dict__.get("_history_frame_verified"):
                    print("验收", *key, round((time.perf_counter() - sent.pop(key)) * 1000))

            monkeypatch.setattr(CodeWebViewer, "_accept_geometry_report", geometry)
            monkeypatch.setattr(CodeWebViewer, "_present_frame", received)

        # 独立于抓屏时钟，按视图和几何代次统计首程提交、验收及首次进入视口。
        track_handoff = os.getenv("DRIFOX_CANVAS_HANDOFF") == "1"
        handoffs = {}
        if track_handoff:
            assert not probe, "交接计时需要单独运行，不能混入抓图和时钟探针"
            on_frame = CodeWebViewer._present_frame

            def track_frame(viewer, *args, **kwargs):
                key = viewer._view_id, viewer._geometry_epoch
                result = on_frame(viewer, *args, **kwargs)
                if key in handoffs and viewer.__dict__.get("_history_frame_verified"):
                    handoffs[key].setdefault("verified_ms", round(1000 * (time.perf_counter() - start), 3))
                return result

            monkeypatch.setattr(CodeWebViewer, "_present_frame", track_frame)

        script_batches = []
        if probe == "all" or track_handoff:
            flush = CodeWebViewer._flush_history_scripts

            def count_batch(viewer):
                if scripts := viewer.__dict__.get("_history_scripts"):
                    script_batches.append(len(scripts))
                    if track_handoff and not phases["return"]:
                        handoffs.setdefault((viewer._view_id, viewer._geometry_epoch), dict(
                            submit_step=tick, submit_ms=round(1000 * (time.perf_counter() - start), 3),
                        ))
                    elif not track_handoff and os.getenv("DRIFOX_CANVAS_TIMELINE"):
                        sent[viewer._view_id, viewer._geometry_epoch] = time.perf_counter()
                        if os.getenv("DRIFOX_CANVAS_CLOCK"):
                            print("积压", viewer._view_id, viewer._process.bytesToWrite())
                            scripts.insert(0, f"window._dfxTimes=[{round(time.time()*1000)}, Date.now()];")
                            scripts.insert(-1, "window._dfxTimes.push(Date.now());")
                            scripts.append(
                                "window._dfxTimes.push(Date.now());"
                                "console.log('pywebview_batch_clock:'+JSON.stringify(window._dfxTimes));"
                                "delete window._dfxTimes;"
                            )
                flush(viewer)

            monkeypatch.setattr(CodeWebViewer, "_flush_history_scripts", count_batch)

        def check_scene(cover, frame, *, exposed):
            from plugins.qt_frontend.widgets.history_scene import RasterScene

            if (probe != "all" or frame is None or not isinstance(frame.data, RasterScene)
                    or not frame.matches(cover)):
                return
            if exposed:
                exposed_scenes.add(cover.token)
            if cover.token in checked_scenes:
                return
            image = QImage(frame.size, frame.image_format)
            image.setDevicePixelRatio(frame.ratio)
            image.fill(0)
            painter = QPainter(image)
            painter.setCompositionMode(QPainter.CompositionMode_Source)
            frame.data.paint(painter, cover.rect(), frame.size.width(), frame.ratio)
            painter.end()
            assert image == frame.decode(cover)
            checked_scenes.add(cover.token)

        if probe:
            dismiss = HistoryCardCover.dismiss

            def compare(cover, page=None):
                frame = getattr(cover, "_frame", None)
                if frame is not None and page is not None:
                    viewer = page.parent()
                    if isinstance(viewer, CodeWebViewer) and not viewer._image.isNull():
                        # 在真实网页接手的同一拍逐像素比较，空白率不能替代交接正确性。
                        old = frame.decode(cover)
                        if old is not None:
                            current = viewer._image
                            if viewer.__dict__.get("_reserve_rows") and current.height() > old.height():
                                current = current.copy(0, 0, current.width(), round(viewer.height() * viewer.devicePixelRatioF()))
                            # 会话回放可能在两次采样之间完成交接。移交前仍须核验整张命令图。
                            check_scene(cover, frame, exposed=not cover.visibleRegion().isEmpty())
                            comparisons.append(old == current)
                            if not comparisons[-1] and probe == "trace":
                                print("交接像素不同", old.size(), viewer._image.size(), cover.visibleRegion().boundingRect(), flush=True)
                        elif probe == "trace":
                            print("交接尺寸失效", frame.size, cover.size(), viewer.size(), flush=True)
                dismiss(cover, page)

            monkeypatch.setattr(HistoryCardCover, "dismiss", compare)

        def apply_viewport_mask(image, rect):
            # 全高消息列伸到标题栏和输入框后方，渐隐按整个视口的坐标插值。
            # 用完整尺寸合成后再裁剪，避免在小图上重算渐变导致边缘舍入差异。
            effect = viewport.graphicsEffect()
            if effect is None or not effect.isEnabled():
                return image
            ratio = viewport.devicePixelRatioF()
            surface = QImage(viewport.size() * ratio, QImage.Format_ARGB32_Premultiplied)
            surface.setDevicePixelRatio(ratio)
            surface.fill(0)
            image.setDevicePixelRatio(ratio)
            painter = QPainter(surface)
            painter.drawImage(rect.topLeft(), image)
            painter.setCompositionMode(QPainter.CompositionMode_DestinationIn)
            painter.fillRect(viewport.rect(), effect.opacityMask())
            painter.end()
            return surface.copy(QRect(rect.topLeft() * ratio, rect.size() * ratio))

        def check_question_tail(widget):
            # 短问题的文字可能已经滚出顶边，只剩气泡下沿。此时改验整个可见气泡的原始像素。
            from plugins.qt_frontend.widgets.session_scene import StaticQuestion

            scene = body.__dict__.get("_session_scene")
            if scene is None or not isinstance(widget, HistorySpan):
                return False
            item = scene.store.items.get(id(widget))
            if not isinstance(item, StaticQuestion) or item.slot() is not widget:
                return False
            index = next((i for i, handle in scene.active.items() if handle() is widget), None)
            if index is None or not item.matches(widget, chat._message_batch[index][0]):
                return False
            top = body.mapTo(viewport, QPoint(item.x, widget.y())) + item.rect.topLeft()
            clip = QRect(top, item.rect.size()).intersected(viewport.rect())
            if top.y() >= 0 or clip.isEmpty():
                return False
            original = item.body.decode(item.size, ratio=item.ratio)
            # 完整原图必须有内容，不能让一张空白缓存自行证明正确。
            gray = original.convertToFormat(QImage.Format_Grayscale8)
            pixels = gray.constBits().asstring(gray.sizeInBytes())
            assert max(pixels) - min(pixels) >= 32
            part = QRect((clip.topLeft() - top) * item.ratio, clip.size() * item.ratio)
            expected = original.copy(part).convertToFormat(QImage.Format_ARGB32_Premultiplied)
            raw = body.grab(clip.translated(-body.pos())).toImage().convertToFormat(expected.format())
            actual = viewport.grab(clip).toImage().convertToFormat(expected.format())
            assert raw == expected and actual == apply_viewport_mask(expected, clip)
            return True

        def blank(widget):
            nonlocal samples, empty, waiting_pixels
            rect = QRect(widget.mapTo(viewport, QPoint()), widget.size()).intersected(viewport.rect())
            if rect.height() < 48 or rect.width() < 128 or widget.visibleRegion().isEmpty():
                return False
            # 采集实际视口内的中部，排除卡片边框。合成语料均为纯正文。
            rect.adjust(32, 4, -32, -4)
            rect.setWidth(rect.width() // 4 * 4)
            # 先看消息列本身是否画出文字。遮罩处理后低对比度的边缘还要与真实视口逐像素核对。
            pixmap = body.grab(rect.translated(-body.pos()))
            if probe == "all" and viewport.graphicsEffect() is not None and viewport.graphicsEffect().isEnabled():
                actual = viewport.grab(rect).toImage().convertToFormat(QImage.Format_ARGB32_Premultiplied)
                assert actual == apply_viewport_mask(pixmap.toImage(), rect)
            # 离屏平台的聊天区域可能透明。先合成背景，否则深色文字和透明黑无法区分。
            surface = QImage(pixmap.size(), QImage.Format_RGB32)
            surface.setDevicePixelRatio(pixmap.devicePixelRatioF())
            surface.fill(QColor(Colors.CONTENT_BG))
            painter = QPainter(surface)
            painter.drawPixmap(0, 0, pixmap)
            painter.end()
            image = surface.convertToFormat(QImage.Format_Grayscale8)
            gray = image.constBits().asstring(image.sizeInBytes())
            samples += 1
            base = gray[0]
            uniform = bytes(1 if abs(i - base) < 32 else 0 for i in range(256))
            if b"\0" in gray.translate(uniform):
                return False
            if probe == "all" and check_question_tail(widget):
                return False
            if probe == "all" and isinstance(widget, CodeWebViewer):
                print("近单色网页", len(gaps) + 1, widget._view_id, widget.visibleRegion().boundingRect(),
                      widget.size(), widget._image.size(), widget.__dict__.get("_history_frame_verified"),
                      bool(widget.page().__dict__.get("_history_cover")), widget._frames_paused,
                      widget._last_resize, widget._image_generation, widget._frame_generation,
                      widget._paint_y, widget._image_y, widget.__dict__.get("_reserve_rows"),
                      bool(widget._canvas_visibility and widget._canvas_visibility.has_snapshot()), flush=True)
            if probe == "trace":
                frame = widget.__dict__.get("_frame")
                print("单色区域", len(gaps), type(widget).__name__, widget.visibleRegion().boundingRect(),
                      widget.size(), frame.size if frame else None, bool(frame and frame.matches(widget)), flush=True)
            waiting_pixels += rect.width() * rect.height()
            empty += 1
            return True

        initial = usage()
        start = time.perf_counter()
        step = int(os.getenv("DRIFOX_CANVAS_WHEEL", "96"))
        # 固定步数在大步长下会提前到达边界。保留总指标，另看真正移动的首程与返程。
        phases = {"outbound": [], "return": [], "edge": [], "stationary": []}
        # 默认保留历史口径。往返组压缩在边界停留的时间，覆盖重复穿越同一批卡片。
        alternate = os.getenv("DRIFOX_CANVAS_ALTERNATE") == "1"
        sequence = ([step] * 35 + [-step] * 35) * 4 if alternate else [step] * 120 + [-step] * 135
        first_outbound = []
        first_dispatch = []
        first_paints = []
        paint_end = []
        if os.getenv("DRIFOX_CANVAS_PAINT_CLOCK") == "1":
            # 只记主窗口本会话的网页绘制。截图检查会增加额外绘制，采样窗口在它之前截止。
            paint = CodeWebViewer.paintEvent

            def stamp(viewer, event):
                paint(viewer, event)
                if body.isAncestorOf(viewer):
                    paint_end.append(time.perf_counter())

            monkeypatch.setattr(CodeWebViewer, "paintEvent", stamp)
        for tick, dy in enumerate(sequence):
            paint_end.clear()
            direction = "outbound" if dy > 0 else "return"
            previous_y = bar.value()
            before = time.perf_counter()
            _wheel(chat, dy)
            dispatch = (time.perf_counter() - before) * 1000
            pinned = anchors() if probe == "all" else None
            qtbot.wait(16)
            last_paint = (paint_end[-1] - before) * 1000 if paint_end else None
            if track_handoff and dy > 0 and not phases["return"]:
                for i, batch in enumerate(chat._batch_cards):
                    if not batch or batch[0].role != "assistant" or (v := batch[0].viewer) is None:
                        continue
                    item = handoffs.get((v._view_id, v._geometry_epoch))
                    if item is None or "visible_step" in item:
                        continue
                    y = v.mapTo(viewport, QPoint()).y()
                    if y + v.height() >= 0 and y <= viewport.height():
                        item.update(index=i, visible_step=tick, ready=bool(
                            not v._image.isNull() and v.__dict__.get("_history_frame_verified")
                            and "verified_ms" in item
                        ))
            if pinned:
                # 不计滚轮本身的位移。只看仍然可见且尺寸未变的同一张已验收卡。
                for index, (identity, height, y) in anchors().items():
                    old = pinned.get(index)
                    if old and old[:2] == (identity, height):
                        shifts.append(abs(y - old[2]))
                        if shifts[-1] > 1:
                            print("锚点漂移", len(gaps) + 1, index, old[2], y, height, bar.value(), bar.maximum(),
                                  chat._viewport_batch_range(), flush=True)
            gaps.append((time.perf_counter() - before) * 1000)
            if (active_scene := body.__dict__.get("_session_scene")) and (rows := active_scene.cache):
                assert rows.used <= rows.budget <= rows._limit
            y, limit = bar.value(), bar.maximum()
            if y != previous_y:
                phase = direction
            else:
                phase = "edge" if y in (0, limit) else "stationary"
            phases[phase].append(gaps[-1])
            if phase == "outbound" and tick < (35 if alternate else 120):
                first_outbound.append(gaps[-1])
                first_dispatch.append(dispatch)
                if last_paint is not None:
                    first_paints.append(last_paint)
            offsets.append(limit - y)
            if probe in ("all", "trace") and os.getenv("DRIFOX_CANVAS_TIMELINE") and len(gaps) <= 90:
                print("步进", len(gaps), chat._viewport_batch_range(), len(chat._pending_lazy_cards),
                      [(idx, bool(c[0].viewer), bool(c[0].viewer and c[0].viewer.__dict__.get("_history_frame_verified")),
                        c[0].height(), c[0].viewer._surface_height() if c[0].viewer else 0,
                        c[0].viewer._view_id if c[0].viewer else 0)
                       for idx, c in enumerate(chat._batch_cards) if c and c[0].role == "assistant"],
                      flush=True)
            spans = body.findChildren(HistorySpan)
            covers = body.findChildren(HistoryCardCover)
            placeholder_ticks += any(not v.visibleRegion().isEmpty() for v in spans)
            cover_ticks += any(not v.visibleRegion().isEmpty() for v in covers)
            if probe:
                before_empty = empty
                for widget in spans + covers:
                    blank(widget)
                if empty != before_empty:
                    waiting_steps.append(len(gaps))
                    blank_ticks += 1
            if probe == "all":
                if scene := body.__dict__.get("_session_scene"):
                    for index, handle in list(scene.active.items()):
                        slot = handle()
                        item = scene.store.items.get(id(slot))
                        if item is None or index in session_checks or slot.visibleRegion().isEmpty():
                            continue
                        top = body.mapTo(viewport, QPoint(item.x, slot.y())) + item.rect.topLeft()
                        clip = QRect(top, item.rect.size()).intersected(viewport.rect())
                        if clip.height() < 48:
                            continue
                        actual = viewport.grab(clip).toImage().convertToFormat(QImage.Format_ARGB32_Premultiplied)
                        original = item.body.decode(item.rect.size() * item.ratio, ratio=item.ratio)
                        part = QRect((clip.topLeft() - top) * item.ratio, clip.size() * item.ratio)
                        expected = original.copy(part).convertToFormat(actual.format())
                        raw = body.grab(clip.translated(-body.pos())).toImage().convertToFormat(actual.format())
                        session_checks[index] = raw == expected and actual == apply_viewport_mask(expected, clip)
                        if not session_checks[index] and len(session_checks) < 3:
                            print("会话像素不同", index, actual.size(), expected.size(), hex(actual.pixel(0, 0)),
                                  hex(expected.pixel(0, 0)), flush=True)
                for cover in covers:
                    if not cover.visibleRegion().isEmpty():
                        check_scene(cover, cover._frame, exposed=True)
                # 独立检查已挂载网页的实际视口像素。抓屏有成本，单列这档测试。
                for viewer in visible_viewers():
                    previous = samples
                    visible_blank += int(blank(viewer))
                    visible_samples += samples - previous
            if len(gaps) % 10 == 0:
                memory.append(footprint())
        qtbot.wait(450)
        assert max(offsets) > 2000 and bar.maximum() - bar.value() <= 2
        if track_handoff:
            seen = [item for item in handoffs.values() if "visible_step" in item]
            print("首程交接", json.dumps(seen), flush=True)
            assert seen and all(item["ready"] for item in seen)
            print("提交至验收中位毫秒", statistics.median(
                item["verified_ms"] - item["submit_ms"] for item in seen
            ), flush=True)
        return dict(
            seconds=round(time.perf_counter() - start, 3),
            max_offset=max(offsets),
            placeholder_ticks=placeholder_ticks,
            cover_ticks=cover_ticks,
            sampled=samples - visible_samples if probe else None,
            blank_regions=empty - visible_blank if probe else None,
            body_samples=visible_samples if probe == "all" else None,
            body_uniform=visible_blank if probe == "all" else None,
            cold_ticks=sum(i <= (35 if alternate else 120) for i in waiting_steps) if probe else None,
            return_ticks=sum(i > (35 if alternate else 120) for i in waiting_steps) if probe else None,
            waiting_area=waiting_pixels if probe and probe != "all" else None,
            waiting_steps=waiting_steps if probe else None,
            blank_ticks=blank_ticks if probe else None,
            scene_checks=len(checked_scenes) if probe == "all" else None,
            exposed_scene_checks=len(exposed_scenes) if probe == "all" else None,
            session_compared=len(session_checks), session_different=list(session_checks.values()).count(False),
            script_batches=[len(script_batches), sum(script_batches)] if probe == "all" else None,
            anchor_samples=len(shifts) if probe == "all" else None,
            anchor_shifts=sum(delta > 1 for delta in shifts) if probe == "all" else None,
            max_shift=max(shifts, default=0) if probe == "all" else None,
            compared=len(comparisons) if probe else None,
            different=comparisons.count(False) if probe else None,
            tick_p95_ms=p95(gaps),
            first_outbound_p95_ms=p95(first_outbound) if first_outbound else None,
            first_dispatch_p95_ms=p95(first_dispatch) if first_dispatch else None,
            first_paint_count=len(first_paints),
            first_paint_p95_ms=p95(first_paints) if first_paints else None,
            memory_samples_mib=memory,
            steps_by_motion={
                key: {"ticks": len(times), "p95_ms": p95(times) if times else None}
                for key, times in phases.items()
            },
            cpu_ms=elapsed(initial),
            mib=[statistics.median(v) for v in zip(*memory)],
            peak_mib=round(max(map(sum, memory)), 2),
            created={part: counts.copy() for part, counts in created.items()},
        )

    def canvas_stats():
        replies = []
        visible_viewers()[-1].requestDebugStats(replies.append)
        qtbot.waitUntil(lambda: bool(replies), timeout=3000)
        if os.getenv("DRIFOX_CANVAS_GPU_STATS") == "1":
            print("GPU_RESULT", json.dumps(replies[0]["gpu_stats"]), flush=True)
        slots = [slot for slot in replies[0]["views"] if slot["shared_canvas"]]
        if enabled and "canvas_count" in replies[0]:
            assert slots
            for slot in slots:
                if slot.get("raster_canvas"):
                    assert slot["canvas_capacity"] == slot["canvas_admission_limit"] == 1
                    assert slot["surface_owner"] == slot["view_id"]
                    assert sum(row["surface_owner"] == slot["view_id"] for row in slots) == 1
                else:
                    assert slot["canvas_capacity"] == 4
            if body.__dict__.get("_servo_paired_surface"):
                groups = replies[0]["canvas_count"]
                surfaces = replies[0]["surface_count"]
                assert 1 <= surfaces <= groups <= 2 * surfaces
                assert all(len(slot["retained_scene"]) == 5 for slot in slots)
                if len(slots) > 4 and groups == 2:
                    assert surfaces == 1
        return dict(
            direct_acks=replies[0].get("direct_acks", 0),
            allocator_idle=replies[0].get("allocator_idle"),
            replays=body.__dict__.get("_scene_replays", 0),
            groups=replies[0].get("canvas_count"),
            surfaces=replies[0].get("surface_count"),
            retained=[slot.get("retained_scene") for slot in slots[:1]],
            frames=[slot.get("script_frames") for slot in slots if slot.get("surface_owner") == slot["view_id"]],
            budget=body.__dict__.get("_frame_budget"),
            reserve=body.__dict__.get("_seed_reserve"),
            members=len(slots),
            software=sum(bool(slot.get("raster_canvas")) for slot in slots),
            paused=sum(slot["paused"] for slot in slots),
            recycling=sum(slot.get("canvas_admission_limit", 4) < slot.get("canvas_capacity", 4) for slot in slots),
        )

    initial_canvas = canvas_stats() if settle_ms else {}
    initial_canvas["mib"] = footprint()
    if os.getenv("DRIFOX_CANVAS_INK") == "trace":
        print(
            "预建状态",
            body.__dict__.get("_servo_paired_surface"),
            chat._rendered_card_count,
            chat._viewport_batch_range(),
            chat._virtual_buffer_batches(),
            [i for i, batch in enumerate(chat._batch_cards) if batch],
            flush=True,
        )
    if os.getenv("DRIFOX_CANVAS_VERIFY_READ"):
        assert "画布逐字节一致" in view._process.stderr
    warmed = body.__dict__.get("_session_scene")
    prep = dict(wait_ms=settle_ms, elapsed_ms=round((time.perf_counter() - started) * 1000, 2),
                cpu_ms=elapsed(prep_before), mib=footprint(), prepared=warmed.prepared if warmed else 0)
    prep["before_mib"] = opening_base
    prep["delta_mib"] = [round(end - base, 2) for end, base in zip(prep["mib"], opening_base)]
    scroll = run_wheel()
    scroll["preparation"] = prep
    if scene := body.__dict__.get("_session_scene"):
        assert not scene.active
        scroll["session_scene"] = [scene.saved, scene.hits, scene.paints, scene.store.used]
        if scene.cache is not None:
            cache = scene.cache
            scroll["rows"] = dict(hits=cache.hits, misses=cache.misses, peak=cache.peak, retained=cache.used,
                                  image_hits=cache.image_hits, bypasses=cache.bypasses)
            # 滚动时预算按需增长，停稳时 clear() 已还原初始预算，峰值保留。
            assert not cache.images and not cache.rows and not cache.used
            assert cache.budget == cache._initial
            assert cache.peak <= cache._limit
        users = scene.store.users
        scroll["resources"] = dict(
            references=sum(users.values()), unique=len(users),
            logical=sum(len(strip.data) * count for strip, count in users.items()),
            unique_bytes=sum(len(strip.data) for strip in users),
            shared_body=sum(len(item.body) - 128 * len(item.body.commands) for item in scene.store.items.values()),
        )
    print("画布分组", initial_canvas, "滚动后", canvas_stats(), flush=True)
    scroll["settled_mib"] = footprint()
    if watch := body.__dict__.get("_servo_scroll_watch"):
        encoder = watch.__dict__.get("encoder")
        scroll["row_jobs"] = watch.row_jobs
        scroll["row_hits"] = watch.row_hits + (encoder.hits if encoder else 0)
        if os.getenv("DRIFOX_HISTORY_PRECOMPRESS") != "1":
            assert scroll["row_jobs"] == scroll["row_hits"] == 0
    before_creation = usage()
    creation_start = time.perf_counter()
    card = chat._append_assistant_message()
    card.start_streaming_anim()
    card.append_text("开始。")
    qtbot.waitUntil(
        lambda: (
            card.viewer is not None
            and card.viewer._is_js_ready
            and bool(card.viewer._run_js_sync("document.body.innerText.includes('开始。')"))
        ),
        timeout=10000,
    )
    creation = dict(
        elapsed_ms=round((time.perf_counter() - creation_start) * 1000, 2),
        cpu_ms=elapsed(before_creation),
        mib=footprint(),
    )
    view = card.viewer
    assert view._shared_canvas == enabled and int(view._process.processId()) == host.pid
    frames = []
    view.framePresented.connect(lambda: frames.append(time.perf_counter()))
    chunks = [chr(0x4E00 + i) * 4 for i in range(80)]
    initial = usage()
    start = time.perf_counter()
    for chunk in chunks:
        card.append_text(chunk)
        qtbot.wait(35)
    qtbot.waitUntil(lambda: "".join(chunks) in (view._run_js_sync("document.body.innerText") or ""), timeout=10000)
    qtbot.wait(300)
    assert len(frames) > 1 and not view._image.isNull()
    stream = dict(
        creation=creation,
        separate=bool(view.__dict__.get("_separate_stream")),
        loans=len(card.__dict__.get("_stream_loans", ())),
        seconds=round(time.perf_counter() - start, 3),
        cpu_ms=elapsed(initial),
        mib=footprint(),
        frames=len(frames),
        present_gap_p95_ms=p95([(b - a) * 1000 for a, b in zip(frames, frames[1:])]),
        bottom_gap=bar.maximum() - bar.value(),
    )
    assert stream["bottom_gap"] <= 2
    if os.getenv("DRIFOX_STREAM_TRACE") == "1":
        output = getattr(view._process, "stderr", "") + view._stderr
        stream["mixed_reuse"] = output.count("混排断点复用")
        print("混排断点复用次数", stream["mixed_reuse"], flush=True)
    final_canvas = canvas_stats()
    stream["direct_acks_total"] = final_canvas["direct_acks"]
    stream["software"] = final_canvas["software"]
    if stream["separate"]:
        assert body.__dict__.get("_servo_paired_surface") and not view._paired_surface
        assert final_canvas["surfaces"] >= 2
    print("流式后画布", final_canvas, flush=True)
    loans = card.__dict__.get("_stream_loans", ())
    before_finish = usage()
    card.finish_streaming()
    qtbot.wait(300)
    stream["finish_cpu_ms"] = elapsed(before_finish)
    stream["finish_mib"] = footprint()
    stream["surfaces"] = final_canvas["surfaces"]
    stream["allocator_idle"] = final_canvas["allocator_idle"]
    if os.getenv("DRIFOX_MEASURE_IDLE") == "1":
        idle = usage()
        stream["idle"] = []
        for delay in (300, 1200, 1500):
            qtbot.wait(delay)
            stream["idle"].append(dict(cpu_ms=elapsed(idle), mib=footprint()))
        stream["allocator_after_idle"] = canvas_stats()["allocator_idle"]
    assert not any(handle() and handle().__dict__.get("_loan") for handle in loans)
    assert not view._error
    print("WINDOW_RESULT", json.dumps(dict(shared=enabled, metric=MEMORY_METRIC, scroll=scroll, stream=stream)), flush=True)
    if os.getenv("DRIFOX_CANVAS_STRICT") == "1":
        # 对照旧版时仍可完整记录失败样本。验收时还须证明走到真实的交接与回放路径。
        assert os.getenv("DRIFOX_CANVAS_INK") == "all"
        assert scroll["sampled"] and scroll["body_samples"] and scroll["anchor_samples"]
        assert scroll["scene_checks"] and scroll["compared"]
        if os.getenv("DRIFOX_SESSION_SCENE") == "1":
            assert scroll["session_compared"] > 0 and scroll["session_different"] == 0
            assert scroll["session_scene"][1] and scroll["session_scene"][2]
        assert scroll["blank_regions"] == scroll["body_uniform"] == 0
        assert scroll["max_shift"] == scroll["different"] == 0
