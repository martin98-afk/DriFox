"""完整聊天主窗口中的长会话滚动和流式输出，显式启用后运行。"""

import json
import os
from pathlib import Path
import statistics
import sys
import time

import psutil
import pytest

from tests.perf.test_servo_shared_canvas import cpu_ms, p95
from tests.ui.test_scroll_stability import _wheel, chat  # noqa: F401
from tools.perf.benchmark_core import footprint_mb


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


@pytest.mark.ui
@pytest.mark.skipif(sys.platform != "darwin" or not os.getenv("DRIFOX_CANVAS_SESSION"), reason="显式运行主窗口基准")
def test_long_chat_scroll_stream(chat, qtbot, monkeypatch):
    from app.widgets.card_viewers import CodeWebViewer
    from app.widgets.servo_view import servo_host_path

    enabled = os.environ.get("DRIFOX_SERVO_SHARED_CANVAS", "1") != "0"
    body = chat.chat_scroll_area.widget()
    bar = chat.chat_scroll_area.verticalScrollBar()

    def visible_viewers():
        return [v for v in body.findChildren(CodeWebViewer) if v._is_js_ready and not v.visibleRegion().isEmpty()]

    qtbot.waitUntil(lambda: bool(visible_viewers()), timeout=10000)
    view = visible_viewers()[-1]
    assert view._shared_canvas == enabled
    host = psutil.Process(int(view._process.processId()))
    assert Path(host.exe()).samefile(servo_host_path())
    processes = (host, psutil.Process())
    qtbot.wait(500)

    def usage():
        return [cpu_ms(p) for p in processes]

    def footprint():
        return [round(footprint_mb(p.pid), 2) for p in processes]

    def elapsed(start):
        return [b - a for a, b in zip(start, usage())]

    def run_wheel():
        memory, gaps, offsets = [], [], []
        placeholder_ticks = 0
        cover_ticks = 0
        from app.widgets.history_span import HistoryCardCover, HistorySpan
        from PyQt5.QtCore import QPoint, QRect
        from PyQt5.QtGui import QColor, QImage, QPainter

        from app.utils.design_tokens import Colors

        viewport = chat.chat_scroll_area.viewport()
        probe = os.getenv("DRIFOX_CANVAS_INK")
        samples = empty = blank_ticks = 0
        comparisons = []
        checked_scenes = set()
        waiting_steps = []
        visible_samples = visible_blank = 0
        waiting_pixels = 0
        shifts = []

        def trace_anchor():
            a = chat.__dict__.get("_viewport_reading_anchor")
            return (bar.value(), bar.maximum(), a and (a[0]._message_index, a[0].y(), a[1]),
                    [(i, c[0].y(), c[0].height(), c[0].is_layout_height_settled(),
                      c[0].viewer and c[0].viewer.__dict__.get("_frame_budget"))
                     for i, c in enumerate(chat._batch_cards) if c and c[0].role == "assistant"
                     and abs(c[0].y() - bar.value()) < 700])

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
                            comparisons.append(old == current)
                            if not comparisons[-1] and probe == "trace":
                                print("交接像素不同", old.size(), viewer._image.size(), cover.visibleRegion().boundingRect(), flush=True)
                        elif probe == "trace":
                            print("交接尺寸失效", frame.size, cover.size(), viewer.size(), flush=True)
                dismiss(cover, page)

            monkeypatch.setattr(HistoryCardCover, "dismiss", compare)

        def blank(widget):
            nonlocal samples, empty, waiting_pixels
            rect = QRect(widget.mapTo(viewport, QPoint()), widget.size()).intersected(viewport.rect())
            if rect.height() < 48 or rect.width() < 128 or widget.visibleRegion().isEmpty():
                return False
            # 采集实际视口内的中部，排除卡片边框。合成语料均为纯正文。
            rect.adjust(32, 4, -32, -4)
            rect.setWidth(rect.width() // 4 * 4)
            pixmap = viewport.grab(rect)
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
        for dy in [step] * 120 + [-step] * 135:
            before = time.perf_counter()
            _wheel(chat, dy)
            pinned = anchors() if probe == "all" else None
            prev_trace = trace_anchor() if pinned else None
            qtbot.wait(16)
            if pinned:
                # 不计滚轮本身的位移。只看仍然可见且尺寸未变的同一张已验收卡。
                for index, (identity, height, y) in anchors().items():
                    old = pinned.get(index)
                    if old and old[:2] == (identity, height):
                        shifts.append(abs(y - old[2]))
                        if shifts[-1] > 1:
                            print("锚点漂移", len(gaps) + 1, index, old[2], y, height, bar.value(), bar.maximum(),
                                  chat._viewport_batch_range(), prev_trace, trace_anchor(), flush=True)
            gaps.append((time.perf_counter() - before) * 1000)
            offsets.append(bar.maximum() - bar.value())
            if probe == "trace" and os.getenv("DRIFOX_CANVAS_TIMELINE") and len(gaps) <= 90:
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
                from app.widgets.history_scene import RasterScene

                for cover in covers:
                    frame = cover._frame
                    if (
                        frame is None or not isinstance(frame.data, RasterScene) or cover.token in checked_scenes
                        or cover.visibleRegion().isEmpty() or not frame.matches(cover)
                    ):
                        continue
                    image = QImage(frame.size, QImage.Format_RGBA8888_Premultiplied)
                    image.setDevicePixelRatio(frame.ratio)
                    image.fill(0)
                    painter = QPainter(image)
                    painter.setCompositionMode(QPainter.CompositionMode_Source)
                    frame.data.paint(painter, cover.rect(), frame.size.width(), frame.ratio)
                    painter.end()
                    assert image == frame.decode(cover)
                    checked_scenes.add(cover.token)
                # 独立检查已挂载网页的实际视口像素。抓屏有成本，单列这档测试。
                for viewer in visible_viewers():
                    previous = samples
                    visible_blank += int(blank(viewer))
                    visible_samples += samples - previous
            if len(gaps) % 10 == 0:
                memory.append(footprint())
        qtbot.wait(450)
        assert max(offsets) > 2000 and bar.maximum() - bar.value() <= 2
        return dict(
            seconds=round(time.perf_counter() - start, 3),
            max_offset=max(offsets),
            placeholder_ticks=placeholder_ticks,
            cover_ticks=cover_ticks,
            sampled=samples - visible_samples if probe else None,
            blank_regions=empty - visible_blank if probe else None,
            body_samples=visible_samples if probe == "all" else None,
            body_uniform=visible_blank if probe == "all" else None,
            cold_ticks=sum(i <= 120 for i in waiting_steps) if probe else None,
            return_ticks=sum(i > 120 for i in waiting_steps) if probe else None,
            waiting_area=waiting_pixels if probe and probe != "all" else None,
            waiting_steps=waiting_steps if probe else None,
            blank_ticks=blank_ticks if probe else None,
            scene_checks=len(checked_scenes) if probe == "all" else None,
            anchor_samples=len(shifts) if probe == "all" else None,
            anchor_shifts=sum(delta > 1 for delta in shifts) if probe == "all" else None,
            max_shift=max(shifts, default=0) if probe == "all" else None,
            compared=len(comparisons) if probe else None,
            different=comparisons.count(False) if probe else None,
            tick_p95_ms=p95(gaps),
            cpu_ms=elapsed(initial),
            mib=[statistics.median(v) for v in zip(*memory)],
        )

    def canvas_stats():
        replies = []
        visible_viewers()[-1].requestDebugStats(replies.append)
        qtbot.waitUntil(lambda: bool(replies), timeout=3000)
        slots = [slot for slot in replies[0]["views"] if slot["shared_canvas"]]
        if enabled and "canvas_count" in replies[0]:
            assert slots and all(slot["canvas_capacity"] == 4 for slot in slots)
            if body.__dict__.get("_servo_paired_surface"):
                groups = replies[0]["canvas_count"]
                surfaces = replies[0]["surface_count"]
                assert 1 <= surfaces <= groups <= 2 * surfaces
                assert all(len(slot["retained_scene"]) == 5 for slot in slots)
                if len(slots) > 4 and groups == 2:
                    assert surfaces == 1
        return dict(
            replays=body.__dict__.get("_scene_replays", 0),
            groups=replies[0].get("canvas_count"),
            surfaces=replies[0].get("surface_count"),
            retained=[slot.get("retained_scene") for slot in slots[:1]],
            frames=[slot.get("script_frames") for slot in slots if slot.get("surface_owner") == slot["view_id"]],
            budget=body.__dict__.get("_frame_budget"),
            reserve=body.__dict__.get("_seed_reserve"),
            members=len(slots),
            paused=sum(slot["paused"] for slot in slots),
            recycling=sum(slot.get("canvas_admission_limit", 4) < slot.get("canvas_capacity", 4) for slot in slots),
        )

    initial_canvas = canvas_stats()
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
    scroll = run_wheel()
    print("画布分组", initial_canvas, "滚动后", canvas_stats(), flush=True)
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
        seconds=round(time.perf_counter() - start, 3),
        cpu_ms=elapsed(initial),
        mib=footprint(),
        frames=len(frames),
        present_gap_p95_ms=p95([(b - a) * 1000 for a, b in zip(frames, frames[1:])]),
        bottom_gap=bar.maximum() - bar.value(),
    )
    assert stream["bottom_gap"] <= 2
    print("流式后画布", canvas_stats(), flush=True)
    card.finish_streaming()
    assert not view._error
    print("WINDOW_RESULT", json.dumps(dict(shared=enabled, scroll=scroll, stream=stream)), flush=True)
