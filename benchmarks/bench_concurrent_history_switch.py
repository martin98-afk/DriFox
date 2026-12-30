"""Split real offscreen history navigation into queue, worker, binding and usable viewport.

The two background runs use the existing deterministic UI-test engine. The pool
control intentionally holds both slots; it is not a production workload.
"""
from __future__ import annotations

import os
import sys
import tempfile
from collections import Counter
from pathlib import Path
from statistics import median
from threading import Event, Thread
from time import perf_counter
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "drifox-zero")]


def measure(ctx):
    from PyQt5.QtCore import QEvent, QEventLoop, QObject, QPoint, QRunnable, Qt, QTimer
    from PyQt5.QtWidgets import QApplication
    from tests.ui.test_scroll_stability import _wheel as wheel

    from benchmarks.bench_scene_fluency import _ensure_visible, _pump, _seed
    from plugins.conversation_engine.core.conversation.activity import ActivityState
    from plugins.conversation_engine.core.conversation.service import ConversationService
    from plugins.conversation_engine.services.clients import by_scope
    from plugins.qt_frontend.capabilities.history_core import _session_manage
    from plugins.qt_frontend.main_widget import _CtxUsageSnapshotTask
    from plugins.qt_frontend.widgets.history_first_paint import (
        LAYOUT_QUIET_HOLD_MS, MAX_WAIT_MS, _QUIET_TICKS, HistoryFirstPaintGate,
    )
    from tests.ui.test_unified_session_flow import _FakeEngine

    if QApplication.platformName() != "offscreen":
        raise RuntimeError("This probe requires offscreen Qt")
    mw, tm = ctx["mw"], ctx["tm"]
    tm.resize(1280, 800)
    _ensure_visible(mw, tm)
    deadline = perf_counter() + 60
    while mw._initialization_in_progress and perf_counter() < deadline:
        _pump(mw, 100)
    assert not mw._initialization_in_progress, "window initialization did not finish"
    print("[switch-split] window initialized", flush=True)
    targets = {
        position: [_seed(mw, f"长历史-{label}-{name}", ctx["session_rounds"], 900) for name in "ABC"]
        for position, label in (("bottom", "贴底"), ("reading", "离底"))
    }
    source = _seed(mw, "短起点", 6, 160)
    stream_ids = [_seed(mw, f"后台-{name}", 3, 160) for name in "AB"]
    print("[switch-split] fixtures saved", flush=True)
    backend = by_scope(mw._window_id).backend
    svc = ConversationService.get_instance()
    pool = mw._gen_thread_pool
    assert pool.maxThreadCount() == 2
    api = _session_manage(mw)
    engines = {}
    seen = Counter()
    stop = Event()
    streams = {}
    active = {}
    rows = []

    def engine(session):
        return engines.setdefault(session.session_id, _FakeEngine(session.session_id))

    def stream(sid, offset):
        if stop.wait(offset):
            return
        while not stop.is_set():
            engines[sid].emit("content_received", "模拟后台流：" + "继续检查会话历史。" * 4)
            if stop.wait(0.025):
                return

    def on_event(sid, event):
        if event["type"] == "stream_chunk":
            seen[sid] += 1

    original_task = _CtxUsageSnapshotTask.__init__
    original_bind = tm._bind_session
    original_read = mw.history_manager.get_session_by_session_id

    def task(obj, fn, callback):
        sample = active.get("sample")
        if sample is None or fn.__qualname__ != "OpenAIChatToolWindow._kick_load_history_messages.<locals>.read":
            return original_task(obj, fn, callback)
        assert "submit" not in sample
        sample["submit"] = perf_counter()
        sample["pool_active_at_submit"] = pool.activeThreadCount()

        def read():
            sample["worker"] = perf_counter()
            try:
                return fn()
            finally:
                sample["worker_end"] = perf_counter()

        return original_task(obj, read, callback)

    def lookup(sid, **kw):
        sample = active.get("sample")
        if sample is None or sid != sample["sid"] or "worker" not in sample or "worker_end" in sample:
            return original_read(sid, **kw)
        t = perf_counter()
        try:
            result = original_read(sid, **kw)
            sample["read_messages"] = len((result or {}).get("messages") or ())
            return result
        finally:
            sample["read_ms"] = (perf_counter() - t) * 1000

    def bind(sid, **kw):
        sample = active.get("sample")
        if sample is None or sid != sample["sid"]:
            return original_bind(sid, **kw)
        sample["bind"] = perf_counter()
        try:
            return original_bind(sid, **kw)
        finally:
            sample["bound"] = perf_counter()

    original_gate_begin = HistoryFirstPaintGate.begin
    original_gate_read = HistoryFirstPaintGate._read_state
    original_gate_reveal = HistoryFirstPaintGate.reveal

    def gate_begin(gate, sid, *args, **kwargs):
        result = original_gate_begin(gate, sid, *args, **kwargs)
        sample = active.get("sample")
        if sample is not None and sid == sample["sid"] and gate.is_waiting:
            sample["gate_begin"] = perf_counter()
        return result

    def reading_geometry():
        card = mw.__dict__.get("_jump_reading_card")
        if card is None or not mw._is_widget_alive(card):
            return None
        area = mw.chat_scroll_area
        bar = area.verticalScrollBar()
        expected = mw.__dict__.get("_jump_reading_offset", 0)
        requested = card.y() - expected
        return {
            "index": getattr(card, "_message_index", None), "card_y": card.y(),
            "viewport_y": card.mapTo(area.viewport(), QPoint()).y(), "offset": expected,
            "value": bar.value(), "maximum": bar.maximum(),
            "clamped": not 0 <= requested <= bar.maximum(),
        }

    def gate_read(gate):
        state = original_gate_read(gate)
        sample = active.get("sample")
        if sample is not None and gate.session_id == sample["sid"] and "gate_begin" in sample:
            tick = {"at": perf_counter(), "state": state}
            if sample["position"] == "reading":
                tick["anchor"] = reading_geometry()
            sample["gate_ticks"].append(tick)
        return state

    def gate_reveal(gate, *args, **kwargs):
        sample = active.get("sample")
        if sample is not None and gate.session_id == sample["sid"] and gate.is_waiting:
            now = perf_counter()
            ticks = sample["gate_ticks"]
            state = ticks[-1]["state"] if ticks else None
            quiet = gate._elapsed_ms() - max(0, (gate._layout_quiet_since - gate._started_at) * 1000)
            hold = 450 if state and state.get("offscreen_pending") else LAYOUT_QUIET_HOLD_MS
            animate = kwargs.get("animate", False)
            if state and state.get("away"):
                reason = "user_away"
            elif animate:
                reason = "layout_quiet" if not state.get("opening_pending") and quiet >= hold else (
                    "reading_fast" if state.get("settled_reading_viewport") and state.get("at_reading_position")
                    else "bottom_fast"
                )
                # Both branches can be true in the same tick; do not assign exclusive causality.
                if reason == "layout_quiet" and gate._settled_bottom_viewport and len(ticks) > 1:
                    prev = ticks[-2]["state"] or {}
                    if prev.get("settled_bottom_viewport") and not prev.get("at_reading_position"):
                        reason = "layout_quiet_and_bottom_fast"
            elif (state and state.get("pending_cards", 0) > 0 and not state.get("unrendered_cards")
                  and gate._visible_stable_samples >= _QUIET_TICKS and not state.get("opening_pending")):
                reason = "stagnant_fallback"
            else:
                reason = "hard_timeout"
            sample.update(reveal=now, reveal_reason=reason, gate_quiet_ms=round(quiet, 3), gate_hold_ms=hold,
                          gate_reveal_elapsed_ms=round(gate._elapsed_ms(), 3))
        return original_gate_reveal(gate, *args, **kwargs)

    class HoldSlot(QRunnable):
        def __init__(self, entered, release):
            super().__init__()
            self.entered, self.release = entered, release

        def run(self):
            self.entered.set()
            self.release.wait(2)

    anchor_probe = os.environ.get("DRIFOX_BENCH_READING_ANCHOR") == "1"

    def stress_anchor():
        from plugins.qt_frontend.widgets.message_card import MessageCard

        anchor = mw.__dict__.get("_jump_reading_card")
        assert anchor is not None
        area = mw.chat_scroll_area
        viewport = area.viewport()
        bar = area.verticalScrollBar()

        def above():
            for i in range(mw.chat_layout.count() - 1, -1, -1):
                card = mw.chat_layout.itemAt(i).widget()
                if (isinstance(card, MessageCard) and card.role == "assistant" and card.height() > 200
                        and card.y() + card.height() + 320 <= bar.value()):
                    return card
            return None

        card = above()
        if card is None:
            index = anchor._message_index
            for i in range(index - 4, max(0, index - 15), -1):
                if mw._message_batch[i][0].get("role") == "assistant":
                    mw._restore_batch_ui(i)
                    _pump(mw, 80)
                    card = above()
                    if card is not None:
                        break
        assert card is not None, "no real assistant card sufficiently above viewport"
        initial = reading_geometry()
        assert initial is not None and not initial["clamped"] and initial["viewport_y"] == initial["offset"]
        if not (anchor.y() < bar.value() + viewport.height() and anchor.y() + anchor.height() > bar.value()):
            return []  # 回退样本可能恢复到边沿；不把视口外的卡算入绘制压力样本。
        measures = []
        painted = []

        class PaintProbe(QObject):
            def eventFilter(self, obj, event):
                if event.type() == QEvent.Type.Paint:
                    painted.append(reading_geometry())
                return False

        observer = PaintProbe()
        anchor.installEventFilter(observer)
        viewport.installEventFilter(observer)
        original_limits = card.minimumHeight(), card.maximumHeight()
        original_height = card.height()
        try:
            for delta in (320, -240, 0):
                painted.clear()
                before = reading_geometry()
                before_height = card.height()
                card.setFixedHeight(original_height + delta)
                mw.chat_layout.invalidate()
                mw.chat_layout.activate()
                landed = reading_geometry()
                immediate_height = card.height()
                viewport.repaint()
                _pump(mw, 60)
                after = reading_geometry()
                assert mw.__dict__.get("_jump_reading_card") is anchor
                assert after is not None
                assert card.y() + card.height() <= bar.value(), "perturbation entered viewport"
                assert painted and all(p is not None and p["index"] == initial["index"] for p in painted)
                measures.append({"height_delta": delta, "card_height_delta": immediate_height - before_height,
                                 "before": before, "landed": landed, "after": after, "paint": painted.copy(),
                                 "target_doc_delta": landed["card_y"] - before["card_y"],
                                 "scroll_delta": landed["value"] - before["value"],
                                 "drift_px": after["viewport_y"] - initial["viewport_y"],
                                 "paint_max_drift_px": max(abs(p["viewport_y"] - initial["viewport_y"]) for p in painted)})
            assert measures[0]["target_doc_delta"] > 0 and measures[1]["target_doc_delta"] < 0, [
                (m["card_height_delta"], m["target_doc_delta"]) for m in measures
            ]
        finally:
            anchor.removeEventFilter(observer)
            viewport.removeEventFilter(observer)
            card.setMinimumHeight(original_limits[0])
            card.setMaximumHeight(original_limits[1])
            _pump(mw, 80)
        return measures

    def one(sid, mode, position):
        assert api["select"](source) and mw._displayed_session_id == source
        _pump(mw, 250)
        saved = sid in mw.__dict__.get("_session_reading_positions", {})
        if mode != "warmup":
            assert saved == (position == "reading"), (sid, mode, position, saved)
        release = Event()
        release_timer = None
        if mode == "pool_control":
            entered = [Event(), Event()]
            for evt in entered:
                pool.start(HoldSlot(evt, release))
            for evt in entered:
                assert evt.wait(2), "could not occupy both shared-pool slots"
            release_timer = QTimer()
            release_timer.setSingleShot(True)
            release_timer.setTimerType(Qt.TimerType.PreciseTimer)
            release_timer.timeout.connect(release.set)

        sample = {"sid": sid, "mode": mode, "position": position, "saved_reading_position": saved, "gate_ticks": []}
        active["sample"] = sample
        before = dict(seen)
        loop = QEventLoop()
        timer = QTimer()
        timer.setTimerType(Qt.TimerType.PreciseTimer)
        gate = mw._history_first_paint_gate()
        area = mw.chat_scroll_area
        viewport = area.viewport()
        bar = area.verticalScrollBar()
        ticks = []

        failure = []

        def ready():
            now = perf_counter()
            ticks.append(now)
            if "bound" not in sample or mw._displayed_session_id != sid or gate.is_waiting:
                return
            if anchor_probe and position == "reading" and mode != "warmup" and "anchor_stress" not in sample:
                # Stop polling while nested event-loop pumps drive the actual layout and paint.
                timer.stop()
                try:
                    sample["anchor_stress"] = stress_anchor()
                except Exception as exc:
                    failure.append(exc)
                    loop.quit()
                    return
                timer.start(4)
                now = perf_counter()
            if "wheel_sent" not in sample:
                assert viewport.isVisible()
                if bar.value() <= 0 or bar.maximum() == 0:
                    return
                sample["scroll_before"] = bar.value()
                sample["wheel_sent"] = now
                wheel(mw, 180)
            if bar.value() < sample["scroll_before"]:
                sample["usable"] = perf_counter()
                sample["scroll_delta"] = sample["scroll_before"] - bar.value()
                loop.quit()

        timer.timeout.connect(ready)
        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        timer.start(4)
        timeout.start(10000)
        try:
            if release_timer is not None:
                release_timer.start(120)
            sample["start"] = perf_counter()
            assert api["request_select"](sid)
            sample["returned"] = perf_counter()
            loop.exec_()
        finally:
            timer.stop()
            timeout.stop()
            if release_timer is not None:
                release_timer.stop()
            release.set()
            active.clear()
        if failure:
            raise failure[0]
        assert "usable" in sample, f"target never became scrollable: {sample}; gate={gate.is_waiting}; bar={bar.value()}/{bar.maximum()}"
        assert sample["scroll_delta"] > 0
        assert sample.get("reveal", 0) >= sample.get("gate_begin", float("inf")), "missing first-paint reveal"
        trace = [(t["at"], t["state"]) for t in sample["gate_ticks"] if t["state"] is not None]
        assert trace, "missing geometry samples"
        if mode != "warmup":
            last = trace[-1][1]
            assert (last["at_reading_position"], last["at_bottom"]) == (
                position == "reading", position == "bottom",
            ), (sid, mode, position, last)
        if position == "bottom":
            mw._on_scroll_to_bottom_clicked()
            deadline = perf_counter() + 3
            while not (mw._should_follow_bottom() and mw._is_view_at_bottom()) and perf_counter() < deadline:
                _pump(mw, 20)
            assert mw._should_follow_bottom() and mw._is_view_at_bottom(), (sid, bar.value(), bar.maximum())

        def record(key, start, end):
            sample[key + "_ms"] = round((end - start) * 1000, 3)

        def last_change(key):
            return max([trace[0][0]] + [right[0] for left, right in zip(trace, trace[1:])
                                       if left[1][key] != right[1][key]])

        bound, reveal = sample["bound"], sample["reveal"]
        record("bound_to_reveal", bound, reveal)
        record("reveal_to_wheel", reveal, sample["wheel_sent"])
        record("visible_last_change", bound, last_change("visible_geometry"))
        record("height_last_change", bound, last_change("layout_height"))
        record("last_geometry_change_to_reveal", max(last_change("visible_geometry"), last_change("layout_height")), reveal)
        for label, predicate in (
            ("body_dispatched", lambda s: s["visible_cards"] > 0 and s["unrendered_cards"] == 0),
            ("visible_ready", lambda s: s["visible_cards"] > 0 and s["pending_cards"] == 0 and not s["opening_pending"]),
        ):
            hits = [at for at, state in trace if predicate(state)]
            if hits:
                record("bound_to_first_" + label, bound, hits[0])
            if predicate(trace[-1][1]):
                last_bad = max((i for i, (_, state) in enumerate(trace) if not predicate(state)), default=-1)
                stable = trace[last_bad + 1][0]
                record("bound_to_final_" + label, bound, stable)
                record("final_" + label + "_to_reveal", stable, reveal)
        assert len(mw._message_batch) == 2 * ctx["session_rounds"]
        assert sample["read_messages"] == 2 * ctx["session_rounds"]
        sample["chunks"] = [seen[s] - before.get(s, 0) for s in stream_ids]
        if mode == "two_streams":
            assert all(svc.activity(s) is not None and svc.activity(s).state is ActivityState.RUNNING for s in stream_ids)
            assert min(sample["chunks"]) > 0
        else:
            assert not any(sample["chunks"])
        stamps = ("start", "submit", "worker", "worker_end", "bind", "bound", "wheel_sent", "usable")
        assert all(sample[b] >= sample[a] for a, b in zip(stamps, stamps[1:]))
        for key, a, b in zip(("request", "queue", "prepare", "qt_delivery", "bind", "until_wheel", "scroll"), stamps, stamps[1:]):
            sample[key + "_ms"] = round((sample[b] - sample[a]) * 1000, 3)
        sample["click_return_ms"] = round((sample["returned"] - sample["start"]) * 1000, 3)
        sample["total_ms"] = round((sample["usable"] - sample["start"]) * 1000, 3)
        sample["max_tick_gap_ms"] = round(max(b - a for a, b in zip([sample["start"], *ticks], ticks)) * 1000, 3)
        print("[switch-split]", mode, sid, {k: v for k, v in sample.items() if k.endswith("_ms")}, sample["chunks"], flush=True)
        rows.append(sample)

    def start_streams():
        stop.clear()
        for sid in stream_ids:
            assert api["select"](sid)
            assert backend.send_message_to_engine("本地模拟流") and engines[sid].is_streaming
            assert svc.activity(sid) is not None and svc.activity(sid).state is ActivityState.RUNNING
            svc.subscribe(sid, on_event)
        assert api["select"](source)
        for i, sid in enumerate(stream_ids):
            t = Thread(target=stream, args=(sid, i * 0.012), daemon=True)
            streams[sid] = t
            t.start()
        _pump(mw, 180)

    def finish_streams():
        stop.set()
        for thread in streams.values():
            thread.join(timeout=2)
            assert not thread.is_alive()
        streams.clear()
        for sid in stream_ids:
            if sid in engines and engines[sid].is_streaming:
                engines[sid].emit("stream_finished", "本地流结束")
            svc.forget_session(sid)
            backend._session_runners.pop(sid, None)
        _pump(mw, 180)

    with patch.object(backend, "_session_engine_factory", engine), patch.object(
        _CtxUsageSnapshotTask, "__init__", task
    ), patch.object(tm, "_bind_session", bind), patch.object(mw.history_manager, "get_session_by_session_id", lookup), \
            patch.object(HistoryFirstPaintGate, "begin", gate_begin), \
            patch.object(HistoryFirstPaintGate, "_read_state", gate_read), \
            patch.object(HistoryFirstPaintGate, "reveal", gate_reveal):
        try:
            for position, ids in targets.items():
                for sid in ids:
                    one(sid, "warmup", position)
            for pair in range(ctx["rounds"]):
                modes = ("idle", "two_streams") if pair % 2 == 0 else ("two_streams", "idle")
                for mode in modes:
                    if mode == "two_streams":
                        start_streams()
                    try:
                        for i in range(3):
                            index = (pair + i) % 3
                            order = tuple(targets) if (pair + i) % 2 == 0 else tuple(reversed(targets))
                            for position in order:
                                one(targets[position][index], mode, position)
                    finally:
                        if mode == "two_streams":
                            finish_streams()
        finally:
            if streams:
                finish_streams()
    for position in targets:
        for mode in ("idle", "two_streams"):
            group = [r for r in rows if r["mode"] == mode and r["position"] == position]
            keys = sorted({k for row in group for k in row if k.endswith("_ms")})
            print("[switch-median]", position, mode, len(group), {
                key: round(median(r[key] for r in group if key in r), 2) for key in keys
            }, dict(Counter(row["reveal_reason"] for row in group)), flush=True)
    return {"switch_split_samples": rows, "answer_chars": 900, "gate_max_wait_ms": MAX_WAIT_MS}


def main():
    from benchmarks import bench_scene_fluency as scene

    original_cwd = os.getcwd()
    import json

    with tempfile.TemporaryDirectory(prefix="drifox_switch_data_", ignore_cleanup_errors=True) as directory:
        (Path(directory) / "app.config").write_text(json.dumps({"General": {"AutoCheckUpdate": False}}), encoding="utf-8")
        os.environ["DRIFOX_DATA_DIR"] = directory
        os.environ["DRIFOX_UI_VISIBLE"] = "0"
        original_isolation = scene.setup_isolation
        scratch = []

        def isolate(*args, **kwargs):
            path = original_isolation(*args, **kwargs)
            scratch.append(path)
            return path

        scene.setup_isolation = isolate
        scene.SCENES["switch_split"] = measure
        sys.argv.extend(["--scenes", "switch_split"])
        original_save = scene.save_result
        failed = []

        def save(metric, report):
            failed.extend(item["error"] for item in report["scenes"].values() if "error" in item)
            return original_save(metric, report)

        scene.save_result = save
        try:
            code = scene.main()
            return code or bool(failed)
        finally:
            import shutil

            os.chdir(original_cwd)
            for path in scratch:
                shutil.rmtree(path, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
