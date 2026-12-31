# -*- coding: utf-8 -*-
"""历史会话首屏逐帧回归（真实 Qt/WebEngine 窗口，合成消息）。

覆盖两条真实链路：
- 短会话（6 轮）：从历史入口打开后，首屏应一次显示，不出现成排空白卡片；
- 长会话（24 轮 + 长回复）：首屏定位最新消息，屏外卡片后续落高不得造成可见跳动。

数据全部为合成消息，写入隔离的临时 DRIFOX_DATA_DIR（conftest 已隔离）。
采样口径：
- 逐帧记录聊天区滚动条、布局中每张消息卡的内容坐标/可见区坐标/渲染状态；
- 逐帧 grab 聊天视口作为人眼证据（PNG/GIF 存临时目录，不做像素断言）；
- 全程不使用 runJavaScript（遵循 tests/ui 的 S2 约束）。

运行： ``python -m pytest tests/ui/test_history_first_paint.py -v``
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
from PyQt5.QtCore import QPoint, QRect

pytestmark = pytest.mark.ui

# 证据产物目录：默认系统临时目录，可用 DRIFOX_FIRST_PAINT_ARTIFACTS 覆盖
ARTIFACT_DIR = Path(
    os.environ.get("DRIFOX_FIRST_PAINT_ARTIFACTS") or (Path(tempfile.gettempdir()) / "drifox_first_paint")
)

LONG_TEXT = "这是历史会话的填充正文，用于撑起卡片高度并触发懒渲染与滚动补偿。" * 12
SHORT_TEXT = "短回复，用于构造首屏能一屏容纳的历史。"


def _make_messages(rounds: int, long_text: bool) -> list[dict]:
    """构造合成历史消息（user/assistant 交替，无真实用户数据）。"""
    answer = LONG_TEXT if long_text else SHORT_TEXT
    messages: list[dict] = []
    for i in range(rounds):
        messages.append({"role": "user", "content": f"第 {i + 1} 个问题：请说明当前实现。"})
        messages.append(
            {
                "role": "assistant",
                "content": f"第 {i + 1} 个回答：\n\n{answer}",
                "model_name": "ui-test-model",
            }
        )
    return messages


def _seed_history(mw, messages: list[dict], title: str) -> str:
    """把合成会话写入隔离的历史存储，并确认内存读链可命中。"""
    sid = f"ui-first-paint-{title}"
    mw.history_manager.save_session(
        messages=messages,
        title=title,
        session_id=sid,
        project="UI测试项目",
    )
    mw.history_manager.flush()
    assert mw.history_manager.get_session_by_session_id(sid), "合成历史会话未写入"
    return sid


def _reset_to_empty_session(mw) -> None:
    """回到空会话起始态，保证每次采样从同一基线出发。"""
    sm = mw.session_manager
    empty = sm.create_new_session()
    if hasattr(sm, "set_current_session"):
        sm.set_current_session(empty)
    mw._display_current_session()
    mw.chat_scroll_area.verticalScrollBar().setValue(0)


def _card_state(mw, viewport) -> list[dict]:
    """采样布局内全部消息卡（内容坐标 + 视口坐标 + 渲染状态）。"""
    from plugins.qt_frontend.widgets.message_card import MessageCard

    content = mw.chat_scroll_area.widget()
    vp_rect = viewport.rect()
    cards: list[dict] = []
    layout = mw.chat_layout
    for i in range(layout.count()):
        item = layout.itemAt(i)
        widget = item.widget() if item else None
        if not isinstance(widget, MessageCard):
            continue
        try:
            card_pos = widget.mapTo(viewport, QPoint(0, 0))
            intersection = QRect(card_pos, widget.size()).intersected(vp_rect)
            hit = viewport.childAt(intersection.center()) if not intersection.isEmpty() else None
            in_view = widget.isVisible() and hit is not None and (hit is widget or widget.isAncestorOf(hit))
            content_y = widget.mapTo(content, QPoint(0, 0)).y() if content is not None else widget.y()
        except RuntimeError:
            continue
        viewer = getattr(widget, "viewer", None)
        rendered = bool(getattr(widget, "_lazy_rendered", False)) and viewer is not None
        js_ready = bool(getattr(viewer, "_is_js_ready", True)) if viewer is not None else False
        cards.append(
            {
                "idx": getattr(widget, "_message_index", -1),
                "role": getattr(widget, "role", "?"),
                "content_y": content_y,
                "viewport_y": card_pos.y(),
                "height": widget.height(),
                "visible": widget.isVisible(),
                "in_view": in_view,
                "rendered": rendered,
                "js_ready": js_ready,
                # 未渲染的问答卡在视口内 = 用户看到的空白/骨架
                "skeleton": (
                    getattr(widget, "role", "") in ("assistant", "tool", "welcome")
                    and (not rendered or not js_ready)
                ),
            }
        )
    return cards


def _frame(mw, viewport, t_ms: float) -> dict:
    """单帧快照：滚动状态 + 全部卡片 + 视口内卡片摘要。"""
    bar = mw.chat_scroll_area.verticalScrollBar()
    cards = _card_state(mw, viewport)
    in_view = [c for c in cards if c["in_view"]]
    return {
        "t": round(t_ms, 1),
        "scroll": bar.value(),
        "maximum": bar.maximum(),
        "pending_lazy": len(mw._pending_lazy_cards),
        "loading": bool(mw._loading_session),
        "cards": cards,
        "view_ids": [c["idx"] for c in in_view],
        "view_skeletons": [c["idx"] for c in in_view if c["skeleton"]],
    }


def _grab_viewport(viewport) -> bytes | None:
    """视口截图（PNG bytes）；仅作人眼证据，失败不阻断。"""
    from PyQt5.QtCore import QBuffer, QIODevice

    try:
        pix = viewport.grab()
    except Exception:  # noqa: BLE001 — grab 在窗口析构竞态下可能失败
        return None
    if pix.isNull():
        return None
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    pix.save(buf, "PNG")
    return bytes(buf.data())


def _save_evidence(name: str, frames: list[dict], images: list[tuple[str, bytes]]) -> None:
    """把逐帧指标与关键帧截图落盘，供人工对比首屏观感。"""
    import json

    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    (ARTIFACT_DIR / f"{name}.json").write_text(
        json.dumps(frames, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    for tag, data in images:
        (ARTIFACT_DIR / f"{name}-{tag}.png").write_bytes(data)


def _skeleton_streak(frames: list[dict]) -> int:
    """首屏阶段「视口内同时出现 ≥2 张空白卡」连续帧数（铺满骨架的直接证据）。"""
    streak = longest = 0
    for f in frames:
        if len(f["view_skeletons"]) >= 2:
            streak += 1
            longest = max(longest, streak)
        else:
            streak = 0
    return longest


def _visible_jump(frames: list[dict], tag: str) -> tuple[int, float]:
    """已渲染卡片在视口内的最大内容坐标位移（排除首次出现/消失帧）。"""
    prev: dict[int, float] = {}
    worst = 0.0
    count = 0
    for f in frames:
        cur = {
            c["idx"]: c["viewport_y"]
            for c in f["cards"]
            if c["in_view"] and c["rendered"] and not c["skeleton"] and isinstance(c["idx"], int) and c["idx"] >= 0
        }
        for idx, y in cur.items():
            if idx in prev:
                delta = abs(y - prev[idx])
                if delta > worst:
                    worst = delta
                if delta > 4:
                    count += 1
        prev = cur
    return count, worst


def _open_history_and_sample(mw, qtbot, sid: str, max_frames: int = 240, *, welcome=False, min_ms=0) -> tuple[list[dict], list]:
    """从历史入口打开会话，逐帧采样到画面静止（贴底 + 懒队列空 + 高度稳定）。"""
    import time

    viewport = mw.chat_scroll_area.viewport()
    record = mw.history_manager.get_session_by_session_id(sid)
    assert record and record.get("messages"), "历史会话读链未命中（内存/DB 均为空）"

    frames: list[dict] = []
    images: list[tuple[str, bytes]] = []
    # 打开前一帧：起始态基线
    frames.append(_frame(mw, viewport, 0.0))

    t0 = time.monotonic()
    if welcome:
        mw.handle_recommended_question(sid, "session")
    else:
        mw._load_session_from_record(record)

    still = 0
    for i in range(max_frames):
        qtbot.wait(16)
        t_ms = (time.monotonic() - t0) * 1000
        snap = _frame(mw, viewport, t_ms)
        frames.append(snap)
        # 关键帧截图：首帧、首屏撑开、静止
        if i in (0, 1, 2, 4, 8, 16, 32, 64) or i == max_frames - 1:
            data = _grab_viewport(viewport)
            if data:
                images.append((f"f{i:03d}", data))
        at_bottom = snap["maximum"] - snap["scroll"] <= 2
        idle = (
            snap["pending_lazy"] == 0
            and not snap["loading"]
            and not snap["view_skeletons"]
            and any(c["in_view"] and self_role(c) and c["rendered"] for c in snap["cards"])
            and at_bottom
        )
        still = still + 1 if idle else 0
        if still >= 12 and t_ms >= min_ms:
            break
    return frames, images


def _assert_first_paint(frames: list[dict], name: str, *, max_skeletons: int = 1) -> None:
    """首屏约定：不成排空白、不来回抖、落定贴底且视口有正文。"""
    assert len(frames) > 5, f"{name}: 采样帧不足 {len(frames)}"
    first_body = next(
        (i for i, f in enumerate(frames) if any(
            c["in_view"] and c["rendered"] and c["js_ready"] and self_role(c) for c in f["cards"]
        )),
        None,
    )
    streak = _skeleton_streak(frames)
    assert streak <= max_skeletons, (
        f"{name}: 首屏连续 {streak} 帧出现 ≥2 张空白卡片（铺骨架）；"
        f"帧摘要={[(f['t'], f['view_skeletons']) for f in frames[:40]]}"
    )
    jump_count, worst = _visible_jump(frames, name)
    assert jump_count == 0, f"{name}: 已显示卡片相对视口跳动 {jump_count} 次，最大 {worst:.1f}px"
    last = frames[-1]
    assert last["maximum"] - last["scroll"] <= 2, (
        f"{name}: 落定未贴底 scroll={last['scroll']} max={last['maximum']}"
    )
    assert last["view_ids"], f"{name}: 落定后视口内没有任何消息卡片"
    assert first_body is not None, f"{name}: 全程未出现已渲染正文"


def self_role(card: dict) -> bool:
    return card["role"] in ("assistant", "tool")


def _run_case(ui_app, qtbot, *, rounds: int, long_text: bool, name: str, welcome=False) -> None:
    tm, mw = ui_app["tm"], ui_app["chat_window"]
    tm.showNormal()
    tm.resize(1120, 760)
    qtbot.wait(300)

    _reset_to_empty_session(mw)
    qtbot.wait(300)
    sid = _seed_history(mw, _make_messages(rounds, long_text), name)
    # 短历史的邻近占位在首屏显示后仍会分批重建，覆盖这段时间的实际绘制。
    frames, images = _open_history_and_sample(mw, qtbot, sid, welcome=welcome, min_ms=3700 if name == "short" else 0)
    _save_evidence(name, frames, images)
    _assert_first_paint(frames, name)


def test_first_paint_short_session(ui_app, qtbot):
    """短会话首屏贴底，翻页阅读后底部落高仍保留阅读位置。"""
    from PyQt5.QtWidgets import QAbstractSlider

    _run_case(ui_app, qtbot, rounds=6, long_text=False, name="short")
    mw = ui_app["chat_window"]
    bar = mw.chat_scroll_area.verticalScrollBar()
    previous_maximum = bar.maximum()
    mw._scroll_to_bottom(sticky_ms=600)
    bar.triggerAction(QAbstractSlider.SliderPageStepSub)
    reading_position = bar.value()
    assert mw._user_intentionally_away_from_bottom and reading_position < previous_maximum

    viewport = mw.chat_scroll_area.viewport()
    visible = [c for c in _card_state(mw, viewport) if c["in_view"] and isinstance(c["idx"], int)]
    anchor = visible[0]

    # 用户正在阅读上文，此时最后一条消息才报告更大的布局高度。
    last = mw._batch_cards[-1][-1]
    last.setFixedHeight(last.height() + 90)
    qtbot.waitUntil(lambda: bar.maximum() > previous_maximum)
    for _ in range(50):
        qtbot.wait(16)
        current = next(c for c in _card_state(mw, viewport) if c["idx"] == anchor["idx"])
        assert current["in_view"] and abs(current["viewport_y"] - anchor["viewport_y"]) <= 2

    # 继续向下翻一页应到达新位置，此后异步布局也不能把读者带回前一页。
    previous = bar.value()
    bar.triggerAction(QAbstractSlider.SliderPageStepAdd)
    qtbot.wait(300)
    assert bar.value() > previous + 100


def test_session_switch_transitions_only_the_chat_viewport(ui_app, qtbot, monkeypatch):
    """历史列表与活动条两种入口均应在卡片摘除前保留上一屏，连切只揭示最后一屏。"""
    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    mw = ui_app["chat_window"]
    ui_app["tm"].showNormal()
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    first = _seed_history(mw, _make_messages(6, False), "switch-first")
    second = _seed_history(mw, _make_messages(12, True), "switch-second")
    mw._switch_to_session_by_id(first)
    gate = mw._history_first_paint_gate()
    qtbot.waitUntil(lambda: not gate.is_waiting and gate._fading is None, timeout=5000)
    viewport = mw.chat_scroll_area.viewport()
    assert viewport.isVisible()
    mw._load_session_from_record({"session_id": second})
    qtbot.waitUntil(lambda: gate.session_id == second and gate.is_waiting)
    assert gate._cover.parentWidget() is viewport
    assert gate._cover._frame is not None
    qtbot.waitUntil(lambda: not gate.is_waiting and gate._fading is None, timeout=5000)

    mw._switch_to_session_by_id(first)
    assert gate._cover._frame is not None
    mw._load_session_from_record({"session_id": second})
    qtbot.waitUntil(lambda: gate.session_id == second and gate.is_waiting)
    assert gate._cover._frame is None
    qtbot.waitUntil(lambda: not gate.is_waiting and gate._fading is None, timeout=5000)
    assert mw._displayed_session_id == second
    assert mw._is_view_at_bottom()


@pytest.mark.parametrize("newer_is_cached", [False, True])
def test_cold_history_switch_keeps_last_selection(ui_app, qtbot, monkeypatch, newer_is_cached):
    from threading import Event, get_ident

    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    history = chat.history_manager
    messages = _make_messages(60, False)
    messages[1]["reasoning_content"] = "历史思考"
    messages.insert(2, {
        "role": "tool", "tool_call_id": "archived", "name": "read",
        "arguments": {"path": "历史.txt"}, "diff": "旧差异", "content": "工具结果",
    })
    first = _seed_history(chat, _make_messages(4, False), "delayed-read")
    newer = "ui-selected-read"
    history.save_session(
        messages=messages, title="selected-read", session_id=newer,
        compaction_state={"note": "已压缩"}, compaction_cache={"kept_count": 8},
        system_prompt="历史提示",
    )
    history.flush()
    history.peek_session_record(first).pop("messages")
    if not newer_is_cached:
        light = history.peek_session_record(newer)
        light.update(messages=[], system_prompt=None, compaction_state={}, compaction_cache={})
    assert history.peek_session_messages(first) is None
    assert bool(history.peek_session_messages(newer)) == newer_is_cached

    entered, release = Event(), Event()
    read = history.get_session_by_session_id
    main_thread = get_ident()

    def delayed(sid, **kwargs):
        if sid == first and get_ident() != main_thread:
            entered.set()
            assert release.wait(10)
        return read(sid, **kwargs)

    monkeypatch.setattr(history, "get_session_by_session_id", delayed)
    try:
        chat._load_session_from_record({"session_id": first})
        qtbot.waitUntil(entered.is_set, timeout=5000)
        chat._load_session_from_record({"session_id": newer, "title": "selected-read"})
        qtbot.waitUntil(lambda: chat.session_manager.get_current_session().session_id == newer, timeout=8000)
        with qtbot.waitSignal(chat._history_load_ready, timeout=5000):
            release.set()
        current = chat.session_manager.get_current_session()
        assert current.session_id == newer
        assert current.system_prompt == "历史提示"
        assert current.compaction_state["note"] == "已压缩"
        assert current.compaction_cache["kept_count"] == 8
        assert current.messages[1]["reasoning_content"] == "历史思考"
        assert current.messages[2]["arguments"] == {"path": "历史.txt"}
        assert current.messages[2]["diff"] == "旧差异"
        if not newer_is_cached:
            assert history.peek_session_messages(newer) is None
    finally:
        release.set()


def test_history_plugin_receives_detached_card_messages(ui_app, qtbot):
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    rows = [{"name": str(i), "qty": i} for i in range(50000)]
    sid = _seed_history(
        chat,
        [
            {"role": "user", "content": "历史问题"},
            {"role": "assistant", "content": "历史正文", "reasoning_content": "历史思考"},
            {
                "role": "tool", "name": "bulk", "tool_call_id": "probe",
                "content": "结果", "arguments": {"payload": {"rows": rows}},
            },
        ],
        "plugin-owned-copy",
    )
    chat.history_manager.peek_session_record(sid).pop("messages")
    seen = []

    def load_panel(batch, host):
        for message in batch:
            if message.get("tool_call_id") == "probe":
                payload = message["arguments"]["payload"]["rows"]
                seen.append((len(payload), payload[-1]["qty"]))
                payload[-1]["qty"] = -1
                batch[0]["reasoning_content"] = "仅卡片使用"
        return []

    registry = UIPluginRegistry.get_instance()
    owner = "history-copy-test"
    registry.register_card_inline_panel(owner, owner, QWidget, history_loader=load_panel)
    try:
        chat._load_session_from_record({"session_id": sid})
        qtbot.waitUntil(lambda: bool(seen), timeout=10000)
        assert seen[0] == (50000, 49999)
        assert 1 in chat._message_batch.bulk_json_batches
        session = chat.session_manager.get_current_session()
        assert session.session_id == sid
        assert session.messages[1]["reasoning_content"] == "历史思考"
        assert session.messages[2]["arguments"]["payload"]["rows"][-1]["qty"] == 49999
        assert chat._message_batch[-1][1]["arguments"]["payload"]["rows"][-1]["qty"] == 49999
        card = chat._batch_cards[-1][-1]
        block = next(block for block in card._content_data if block.get("tool_call_id") == "probe")
        assert block["arguments"]["payload"]["rows"] == rows
    finally:
        registry.unload_plugin(owner)
        _reset_to_empty_session(chat)


def test_first_paint_long_session(ui_app, qtbot):
    """长会话：24 轮长回复，屏外卡片落高不得带动可见区跳动。"""
    _run_case(ui_app, qtbot, rounds=24, long_text=True, name="long")


def test_heavy_history_delivers_last_paragraph(ui_app, qtbot):
    from plugins.qt_frontend.widgets import card_viewers

    mw = ui_app["chat_window"]
    _reset_to_empty_session(mw)
    messages = _make_messages(1, False)
    messages[1]["content"] = ("长历史的一段正文。\n\n```python\nprint(42)\n```\n\n" * 2800) + "最终段落已到达"
    sid = _seed_history(mw, messages, "heavy-history")
    mw._switch_to_session_by_id(sid)

    def heavy_viewer():
        for batch in mw._batch_cards:
            for card in batch or []:
                if card.role == "assistant" and isinstance(card.viewer, card_viewers.CodeWebViewer):
                    return card.viewer
        return None

    qtbot.waitUntil(lambda: heavy_viewer() is not None, timeout=10000)
    viewer = heavy_viewer()
    qtbot.waitUntil(lambda: bool(viewer.__dict__.get("_history_text_scheduled")), timeout=10000)
    qtbot.waitUntil(
        lambda: bool(viewer._run_js_sync("document.body.textContent.includes('最终段落已到达')")), timeout=10000
    )
    qtbot.waitUntil(lambda: viewer._document_height > mw.chat_scroll_area.height())
    assert not viewer.__dict__.get("_history_text_failed")


def test_mixed_history_uses_native_text_and_renders_plugin_markup(ui_app, qtbot, monkeypatch):
    from PyQt5.QtWidgets import QLabel

    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
    from plugins.qt_frontend.widgets.markdown_block_viewer import MarkdownBlockViewer

    monkeypatch.setenv("DRIFOX_RENDER_CHANNEL_AUTO", "1")
    monkeypatch.delenv("DRIFOX_QT_RENDERER", raising=False)
    monkeypatch.setenv("DRIFOX_FIRST_PAINT_BATCHES", "0")
    mw = ui_app["chat_window"]
    _reset_to_empty_session(mw)
    registry = UIPluginRegistry.get_instance()
    owner = "ui-history-render-test"
    registry.register_fence_renderer(owner, "historytest", lambda code, ctx: "<strong>Fence rendered</strong>")
    registry.register_content_renderer(owner, "historytest", lambda data, ctx: "<strong>Custom rendered</strong>")
    try:
        messages = _make_messages(2, False)
        messages[1]["content"] = "Native history text"
        messages[3]["content"] = "Before\n\n```historytest\npayload\n```"
        sid = _seed_history(mw, messages, "plugin-routing")
        mw._load_session_from_record(mw.history_manager.get_session_by_session_id(sid))
        qtbot.waitUntil(lambda: not mw._loading_session and not mw._pending_lazy_cards)
        cards = [card for batch in mw._batch_cards for card in batch or [] if card.role == "assistant"]
        assert len(cards) == 2
        qtbot.waitUntil(lambda: all(c.viewer is not None for c in cards))
        native, fence = (card.viewer for card in cards)
        assert isinstance(native, MarkdownBlockViewer)
        assert any("Native history text" in label.text() for label in native.findChildren(QLabel))
        assert isinstance(fence, CodeWebViewer)
        mw._recount_rendered_cards()
        # 整窗配额还包括后台保留的会话。当前会话只有插件回复占用一个网页。
        assert mw._rendered_card_count - mw._kept_rendered_pages() == 1

        def has_text(expected):
            result = []
            fence.page().runJavaScript("document.body.innerText", result.append)
            qtbot.waitUntil(lambda: bool(result))
            return expected in (result[0] or "")

        qtbot.waitUntil(lambda: has_text("Fence rendered"), timeout=10000)
        cards[-1].set_content([
            {"type": "text", "text": "Mixed history text"},
            {"type": "custom", "custom_type": "historytest", "data": {}},
        ])
        qtbot.waitUntil(lambda: has_text("Custom rendered"), timeout=10000)
    finally:
        _reset_to_empty_session(mw)
        registry.unload_plugin(owner)


def test_first_paint_welcome_recent_session(ui_app, qtbot):
    """欢迎卡片的最近会话经 session 动作按 ID 打开，不走历史列表入口。"""
    _run_case(ui_app, qtbot, rounds=6, long_text=False, name="welcome_recent", welcome=True)


def test_detached_welcome_returns_to_home_after_loading_history(ui_app, qtbot):
    mw = ui_app["chat_window"]
    _reset_to_empty_session(mw)
    welcome = mw._get_or_create_welcome_card()
    sid = _seed_history(mw, _make_messages(6, False), "detached-welcome")
    mw._load_session_from_record(mw.history_manager.get_session_by_session_id(sid))
    qtbot.waitUntil(lambda: mw._displayed_session_id == sid and welcome.isHidden())

    from plugins.qt_frontend.widgets.message_card import _EmptyWelcomeViewer

    mw._notify_history_data_changed(broadcast=False)
    assert mw._get_or_create_welcome_card() is welcome
    _reset_to_empty_session(mw)
    shown = mw._get_or_create_welcome_card()
    qtbot.waitUntil(lambda: isinstance(shown.viewer, _EmptyWelcomeViewer))
    assert "detached-welcome" not in shown.viewer.text()


def test_long_history_rail_latest_click_stays_on_question(ui_app, qtbot):
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest

    tm, mw = ui_app["tm"], ui_app["chat_window"]
    tm.showNormal()
    tm.resize(1500, 850)
    _reset_to_empty_session(mw)
    sid = _seed_history(mw, _make_messages(72, True), "rail-jump")
    record = mw.history_manager.get_session_by_session_id(sid)
    mw._load_session_from_record(record)
    edge = mw._question_edge
    qtbot.waitUntil(lambda: len(edge.rows) == 72 and not mw._loading_session)
    qtbot.wait(450)
    rail = edge.surface
    assert rail.geometry().left() == tm._chat_wrapper.mapToGlobal(QPoint()).x()

    # 先定位尚未建卡的第一问，紧接着改点另一段，等待分页与网页实际高度上报。
    QTest.mouseClick(rail, Qt.LeftButton, pos=QPoint(2, 6))
    point = QPoint(2, rail.height() // 2)
    expected = rail.row_at(point)
    QTest.mouseClick(rail, Qt.LeftButton, pos=point)
    qtbot.waitUntil(lambda: mw._jump_reading_card is not None, timeout=15000)
    target = mw._jump_reading_card
    assert target._source_message["content"] == record["messages"][2 * expected]["content"]
    bar = mw.chat_scroll_area.verticalScrollBar()
    qtbot.wait(1600)
    # 消息的跳转落点随标题渐变一起移动；后续异步落高也要保持这一偏移。
    offset = mw._session_bar.message_overlap
    assert offset > mw._session_bar.height()
    assert abs(bar.value() - min(target.y() - offset, bar.maximum())) <= 2

    # 跳转期间只补途经批次的位置，目标下方的回复仍应在视口内完成网页渲染。
    viewport = mw.chat_scroll_area.viewport()
    qtbot.waitUntil(
        lambda: any(c["idx"] == 2 * expected + 1 and c["in_view"] and c["js_ready"] for c in _card_state(mw, viewport)),
        timeout=5000,
    )

    # 模拟一个迟到的上方卡片高度变化，已经结束的首次定位仍能守住目标。
    idx = mw.chat_layout.indexOf(target)
    assert idx > 0
    above = mw.chat_layout.itemAt(idx - 1).widget()
    above.setFixedHeight(above.height() + 180)
    qtbot.wait(200)
    assert abs(bar.value() - min(target.y() - offset, bar.maximum())) <= 2
    # 总高度维持不变时只有卡片 Move，没有容器 Resize/LayoutRequest。
    target.move(target.x(), target.y() + 24)
    assert abs(bar.value() - min(target.y() - offset, bar.maximum())) <= 2
    mw._mark_user_scroll_input()
    assert mw._jump_reading_card is None


def test_history_rail_first_question_then_scroll_to_middle(ui_app, qtbot):
    """跨过首屏窗口跳到第一问，再滚到半程，视口内必须有中段的真实回复。"""
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest

    win, mw = ui_app["tm"], ui_app["chat_window"]
    win.showNormal()
    win.resize(1120, 760)
    _reset_to_empty_session(mw)
    messages = _make_messages(240, False)
    sid = _seed_history(mw, messages, "rail-first-then-middle")
    mw._switch_to_session_by_id(sid)
    edge = mw._question_edge
    qtbot.waitUntil(lambda: len(edge.rows) == 240 and not mw._loading_session)
    rail = edge.surface
    QTest.mouseClick(rail, Qt.LeftButton, pos=QPoint(2, 6))
    viewport = mw.chat_scroll_area.viewport()

    def reply_visible(first, last):
        for state in _card_state(mw, viewport):
            idx = state["idx"]
            if not (first <= idx <= last and state["role"] == "assistant" and state["in_view"]):
                continue
            if not state["rendered"] or not state["js_ready"]:
                continue
            card = mw._batch_cards[idx][0]
            if card.is_layout_height_settled() and card.viewer.isVisible():
                return card.get_plain_text().strip() == messages[idx]["content"].strip()
        return False

    qtbot.waitUntil(lambda: reply_visible(1, 1), timeout=10000)
    assert mw._jump_reading_card.get_plain_text().strip() == messages[0]["content"]
    bar = mw.chat_scroll_area.verticalScrollBar()
    mw._mark_user_scroll_input()
    bar.setValue(bar.maximum() // 2)
    qtbot.waitUntil(lambda: reply_visible(200, 280), timeout=10000)


def test_hidden_timeline_builds_current_session_when_shown(ui_app, qtbot, monkeypatch):
    from tests.main_window_source import method_module

    mw = ui_app["chat_window"]
    preview = mw.node_preview
    preview.hide()
    built = []
    navigation = method_module("_update_node_preview")
    build = navigation.build_node_preview_from_session

    def record_build(session, *args, **kwargs):
        built.append(session.session_id)
        return build(session, *args, **kwargs)

    monkeypatch.setattr(navigation, "build_node_preview_from_session", record_build)
    try:
        for rounds in (4, 7):
            sid = _seed_history(mw, _make_messages(rounds, False), f"timeline-{rounds}")
            mw._switch_to_session_by_id(sid)
            qtbot.waitUntil(lambda: len(mw._question_edge.rows) == rounds and not mw._loading_session)
            assert sid not in built
            preview.show()
            qtbot.waitUntil(lambda: len(preview._nodes) == rounds)
            mw._update_node_preview()
            assert built.count(sid) == 1
            preview.hide()
    finally:
        preview.hide()


def test_narrow_history_preview_preserves_message_width(ui_app, qtbot):
    tm, mw = ui_app["tm"], ui_app["chat_window"]
    tm.showNormal()
    tm.resize(830, 760)
    _reset_to_empty_session(mw)
    sid = _seed_history(mw, _make_messages(2, True), "rail-narrow")
    mw._load_session_from_record(mw.history_manager.get_session_by_session_id(sid))
    qtbot.waitUntil(lambda: len(mw._question_edge.rows) == 2 and not mw._loading_session)
    qtbot.wait(600)
    edge = mw._question_edge
    area = mw.chat_scroll_area

    def widths():
        return area.viewport().width(), mw._batch_cards[-1][-1].width()

    initial = widths()
    edge.expand(keyboard=True)
    qtbot.wait(250)
    assert edge.preview.isVisible() and widths() == initial
    edge.collapse(immediate=True)
    assert widths() == initial


def _slider_rect(bar):
    from PyQt5.QtWidgets import QStyle, QStyleOptionSlider

    option = QStyleOptionSlider()
    bar.initStyleOption(option)
    return bar.style().subControlRect(QStyle.CC_ScrollBar, option, QStyle.SC_ScrollBarSlider, bar)


def _slider_event(bar, event, pos, button, buttons):
    from PyQt5.QtCore import QPointF, Qt
    from PyQt5.QtGui import QMouseEvent
    from PyQt5.QtWidgets import QApplication

    mouse_event = QMouseEvent(event, QPointF(pos), QPointF(bar.mapToGlobal(pos)), button, buttons, Qt.NoModifier)
    QApplication.sendEvent(bar, mouse_event)


@pytest.mark.parametrize("settled_start", [False, True], ids=["opening", "reading"])
def test_long_history_scrollbar_drag_reaches_first_round(ui_app, qtbot, settled_start):
    from PyQt5.QtCore import QEvent, Qt

    mw = ui_app["chat_window"]
    win = ui_app["tm"]
    win.showNormal()
    win.resize(1120, 760)
    _reset_to_empty_session(mw)
    sid = _seed_history(mw, _make_messages(600, True), "scrollbar-drag")
    mw._switch_to_session_by_id(sid)
    bar = mw.chat_scroll_area.verticalScrollBar()

    qtbot.waitUntil(lambda: not mw._loading_session and not mw._pending_lazy_cards and bar.maximum() > 0)
    # 先让当前回复完成排版，再拖离，确保真实网页可以交给远端落点。
    if settled_start:
        qtbot.waitUntil(
            lambda: any(
                cards and cards[0].role == "assistant" and cards[0].is_layout_height_settled()
                for cards in mw._batch_cards
            ),
            timeout=10000,
        )
    qtbot.wait(700)
    for fraction in (0.5, 0.0):
        start = _slider_rect(bar).center()
        end = round(bar.height() * fraction)
        _slider_event(bar, QEvent.MouseButtonPress, start, Qt.LeftButton, Qt.LeftButton)
        assert bar.isSliderDown()
        for step in range(1, 33):
            pos = QPoint(start.x(), round(start.y() + (end - start.y()) * step / 32))
            _slider_event(bar, QEvent.MouseMove, pos, Qt.NoButton, Qt.LeftButton)
            qtbot.wait(10)
            if pos.y() > _slider_rect(bar).height():
                assert abs(_slider_rect(bar).center().y() - pos.y()) <= 3
        # 记录标题下方第一条可读的消息。偏移仍按原始视口坐标保存。
        viewport = mw.chat_scroll_area.viewport()
        start_y = mw._session_bar.geometry().bottom() + 1 - viewport.mapTo(mw, QPoint()).y()
        end_y = mw._bottom_input_container.y() - viewport.mapTo(mw, QPoint()).y()
        landing = None
        if fraction:
            gap = mw.chat_layout.spacing()
            for first, ph in mw._batch_placeholders.items():
                depth = bar.value() + start_y - ph.y()
                if ph.isVisible() and -gap <= depth < ph.height():
                    count, step = ph.__dict__.get("_history_span", (1, ph.height() + gap))
                    row = min(count - 1, (depth + gap) // step)
                    landing = first + row, start_y + row * step - depth
                    break
            assert landing is not None
        _slider_event(bar, QEvent.MouseButtonRelease, pos, Qt.LeftButton, Qt.NoButton)
        if landing is not None:
            idx, expected_y = landing
            qtbot.waitUntil(lambda: bool(mw._batch_cards[idx] and mw._batch_cards[idx][0].isVisible()))
            card = mw._batch_cards[idx][0]
            # 整段占位按平均行高估算，落在短提问尾部的偏移可能超过整张卡片。
            # 此时按阅读锚点约定显示这条消息的最后一屏，不能把它推到视口外。
            if start_y - expected_y >= card.height():
                expected_y = min(start_y, end_y - card.height())
            for _ in range(50):
                assert abs(card.mapTo(viewport, QPoint()).y() - expected_y) <= 2
                qtbot.wait(16)

        def settled_reply_visible():
            if landing is not None:
                assert abs(card.mapTo(viewport, QPoint()).y() - expected_y) <= 2
            return any(
                c["in_view"] and c["role"] == "assistant" and c["js_ready"]
                and mw._batch_cards[c["idx"]][0].is_layout_height_settled()
                for c in _card_state(mw, viewport)
            )

        # 冷网页的加载时长随机器负载变化；采到排版落定的回复才检查最终位置。
        qtbot.waitUntil(settled_reply_visible, timeout=10000)
        visible = [c for c in _card_state(mw, viewport) if c["in_view"]]
        if fraction:
            assert any(500 <= c["idx"] <= 700 for c in visible)
            anchor = next(c for c in visible if c["viewport_y"] + c["height"] > start_y)
            other = _seed_history(mw, _make_messages(8, False), "scrollbar-other")
            mw._switch_to_session_by_id(other)
            qtbot.waitUntil(lambda: mw._displayed_session_id == other and not mw._loading_session)
            mw._switch_to_session_by_id(sid)

            def restored():
                cards = mw._batch_cards[anchor["idx"]]
                return bool(
                    cards
                    and cards[0].isVisible()
                    and cards[0].is_layout_height_settled()
                    and abs(cards[0].y() - bar.value() - anchor["viewport_y"]) <= 1
                    and not mw._history_first_paint_gate().is_waiting
                )

            qtbot.waitUntil(restored, timeout=10000)
        else:
            assert bar.value() == 0 and visible[0]["idx"] == 0


def test_history_cards_forward_wheel_to_chat_host(ui_session, qtbot):
    """历史卡直接由消息列持有，用户与助手卡的页脚和滚轮仍能找到聊天宿主。"""
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QWheelEvent

    mw = ui_session
    bar = mw.chat_scroll_area.verticalScrollBar()
    qtbot.waitUntil(lambda: not mw._loading_session and not mw._history_first_paint_gate().is_waiting)
    by_role = {card.role: card for batch in mw._batch_cards if batch for card in batch}
    for role in ("assistant", "user"):
        card = by_role[role]
        assert card.parentWidget() is mw.chat_container
        ctx = card._footer_stat_context()
        assert ctx["main_widget"] is mw and ctx["window_id"] == mw._window_id
        start = bar.value()
        pos = card.rect().center()
        wheel = QWheelEvent(
            pos, card.mapToGlobal(pos), QPoint(), QPoint(0, 120), Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False
        )
        wheel.ignore()
        card.wheelEvent(wheel)
        assert wheel.isAccepted() and bar.value() < start


def test_small_wheel_keeps_visible_reply_when_history_height_settles(ui_session, qtbot):
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QWheelEvent

    mw = ui_session
    bar = mw.chat_scroll_area.verticalScrollBar()
    # 懒队列出清时，相邻批次仍可能是占位，或正在用实测高度替换估高。
    # 让整窗先贴底落定，再单独施加下面的 2000px 变化。
    def ready():
        batches = mw._batch_cards
        return (
            not mw._loading_session
            and not mw._pending_lazy_cards
            and not mw._history_first_paint_gate().is_waiting
            and not mw._virtual_scroll_timer.isActive()
            and not mw._scroll_sync_timer.isActive()
            and bar.value() == bar.maximum() > 0
            and len(batches) >= 3
            and all(batches[i] and batches[i][0].is_layout_height_settled() for i in (-3, -1))
        )

    qtbot.waitUntil(ready, timeout=10000)
    history = mw._batch_cards[-3][0]
    tail = mw._batch_cards[-1][0]
    # 控制上方历史回复从占位高度落定的时间，让真实滚轮输入落在两次布局之间。
    minimum, maximum = history.minimumHeight(), history.maximumHeight()
    initial_max = bar.maximum()
    try:
        history.setFixedHeight(history.height() + 2000)
        qtbot.waitUntil(lambda: bar.maximum() >= initial_max + 1900)
        bar.setValue(bar.maximum())
        pos = tail.rect().center()
        wheel = QWheelEvent(
            pos,
            tail.mapToGlobal(pos),
            QPoint(0, 12),
            QPoint(),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.ScrollUpdate,
            False,
        )
        tail.wheelEvent(wheel)
        assert bar.maximum() - bar.value() == 12
        offset = tail.y() - bar.value()
    finally:
        history.setMinimumHeight(minimum)
        history.setMaximumHeight(maximum)
    qtbot.waitUntil(lambda: bar.maximum() == initial_max)
    assert tail.y() - bar.value() == offset
    assert bar.maximum() - bar.value() == 12


def test_recycle_during_history_excerpt_handoff(ui_app, qtbot):
    """网页已盖住遮罩时切走，复用的骨架必须恢复原背景。"""
    from PyQt5 import sip

    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
    from plugins.qt_frontend.widgets.history_span import HistoryCardCover

    mw = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(mw)
    try:
        messages = _make_messages(2, True)
        messages[-1]["content"] += "\n\n**格式化正文**"
        sid = _seed_history(mw, messages, "recycle-handoff")
        mw._load_session_from_record({"session_id": sid})
        qtbot.waitUntil(
            lambda: (
                mw._displayed_session_id == sid
                and not mw._loading_session
                and not mw._history_first_paint_gate().is_waiting
            ),
            timeout=10000,
        )
        card = mw._batch_cards[-1][0]
        viewer = card.viewer
        assert isinstance(viewer, CodeWebViewer)
        qtbot.waitUntil(lambda: viewer._is_js_ready and card.is_layout_height_settled(), timeout=10000)
        page = viewer.page()
        cover = HistoryCardCover(card)
        cover.attach_viewer(viewer)
        if cover._web_surface is None:
            cover.dismiss(page)
            pytest.skip("该平台使用普通 Qt 叠放，不需要网页交接底色")

        style = f"document.getElementById('dfx-history-backdrop-{cover.token}') !== null"
        installed = []
        page.runJavaScript(cover.prepare_web_content("") + style, installed.append)
        qtbot.waitUntil(lambda: bool(installed))
        assert installed == [True]
        cover.reveal_web_content(page)
        assert card.detach_viewer()
        assert "_history_cover" not in page.__dict__
        remaining = []
        page.runJavaScript(style, remaining.append)
        qtbot.waitUntil(lambda: bool(remaining) and sip.isdeleted(cover))
        assert remaining == [False]
    finally:
        _reset_to_empty_session(mw)


def test_history_edit_diff_keeps_scrollbar_interactive(ui_app, qtbot, monkeypatch, tmp_path):
    """大文件差异统计在途时，用户能正常握住滑块；完成后更改栏按实际增删行数显示。"""
    from threading import Event, get_ident

    from PyQt5.QtCore import QEvent, Qt

    from plugins.storage_backend.store.session_store import SessionStore
    from plugins.tool_backend.toolkit.registry import ToolRegistry
    from tools.eol_guard import write_text_keep_eol

    mw = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(mw)
    name = "ui_history_edit_probe"
    registry = ToolRegistry.get_instance()
    assert registry.register(name, {}, source="plugin:ui-history-diff", danger="safe", group="文件写入")
    entered, release = Event(), Event()
    gui_thread = get_ident()
    worker_threads = []
    import sys
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    ui_registry = UIPluginRegistry.get_instance()
    assert ui_registry.load_plugin("system-file-changes", Path(__file__).resolve().parents[2] / "plugins/system-file-changes")
    controller = sys.modules["ui_plugin_system_file_changes.controller"]
    compute = controller.compute_file_changes

    def hold_diff(operations):
        worker_threads.append(get_ident())
        entered.set()
        if get_ident() == gui_thread or not release.wait(10):
            raise AssertionError("文件差异计算必须在后台执行")
        return compute(operations)

    try:
        old, new = tmp_path / "old.txt", tmp_path / "new.txt"
        rows = 24000
        # 行首的 -- / ++ 是实际正文，计数时仍须包含这些行。
        write_text_keep_eol(old, "".join(f"-- before {i}\n" for i in range(rows)))
        write_text_keep_eol(new, "".join(f"++ after {i}\n" for i in range(rows)))
        messages = _make_messages(60, True)
        call_id = "edit-last-round"
        messages[-1:-1] = [
            {
                "role": "assistant", "reasoning_content": "编辑前检查",
                "tool_calls": [{"id": call_id, "type": "function", "function": {"name": name, "arguments": "{}"}}],
            },
            {"role": "tool", "name": name, "tool_call_id": call_id, "content": "完成"},
        ]
        sid = _seed_history(mw, messages, "edit-diff")
        assert SessionStore.get_instance().record_file_operation(sid, call_id, name, str(new), str(old))
        mw.history_manager.peek_session_record(sid).pop("messages")
        monkeypatch.setattr(controller, "compute_file_changes", hold_diff)
        mw._load_session_from_record({"session_id": sid})
        qtbot.waitUntil(entered.is_set, timeout=10000)
        assert worker_threads and gui_thread not in worker_threads
        bar = mw.chat_scroll_area.verticalScrollBar()
        assert bar.maximum() > 0
        pos = _slider_rect(bar).center()
        initial = bar.value()
        toward_middle = QPoint(0, -2 if pos.y() > bar.height() // 2 else 2)
        _slider_event(bar, QEvent.MouseButtonPress, pos, Qt.LeftButton, Qt.LeftButton)
        try:
            _slider_event(bar, QEvent.MouseMove, pos + toward_middle, Qt.NoButton, Qt.LeftButton)
            assert bar.value() != initial and bar.isSliderDown() and not release.is_set()
            _slider_event(bar, QEvent.MouseMove, pos, Qt.NoButton, Qt.LeftButton)
        finally:
            _slider_event(bar, QEvent.MouseButtonRelease, pos, Qt.LeftButton, Qt.NoButton)
        release.set()
        card = mw._batch_cards[-1][0]
        qtbot.waitUntil(lambda: card.get_inline_panel("file-changes") is not None)
        panel = card.get_inline_panel("file-changes")
        assert panel.parentWidget().header.disclosure.accessibleDescription() == f"1 个文件，新增 {rows} 行，删除 {rows} 行"
        assert panel.parentWidget().collapsed and panel.isHidden()
        assert [(row["additions"], row["deletions"]) for row in panel.rows] == [(rows, rows)]
        assert any(block.get("tool_call_id") == call_id for block in card._content_data)
    finally:
        release.set()
        ui_registry.unload_plugin("system-file-changes")
        registry.unregister(name)
        _reset_to_empty_session(mw)


def test_short_thumb_drag_into_prebuilt_history_reply(ui_app, qtbot):
    """冷开富文本长历史，静置后小幅上拖。记录真实进程内存，核对近邻页已可读。"""
    from statistics import median
    from time import perf_counter

    from PyQt5.QtCore import QEvent, Qt

    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
    from tools.ui_driver import memory

    mw = ui_app["chat_window"]
    win = ui_app["tm"]
    old_geometry = win.saveGeometry()
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)

    def sample(label):
        observations = []
        for _ in range(5):
            observations.append(memory())
            qtbot.wait(20)
        keys = ("main_private_mb", "main_ws_mb", "webengine_rss_mb", "webengine_count")
        stats = {}
        for key in keys:
            values = [row[key] for row in observations if row[key] is not None]
            stats[key] = median(values) if values else None
        print(f"[history-memory] {label} {stats}")

    try:
        win.showNormal()
        win.resize(1120, 760)
        _reset_to_empty_session(mw)
        messages = _make_messages(600, True)
        for msg in messages[1::2]:
            msg["content"] += "\n\n**格式化正文**\n\n`函数()`"
        sid = _seed_history(mw, messages, "short-thumb-drag")
        record = mw.history_manager.peek_session_record(sid)
        assert record is not None
        record.pop("messages")
        assert mw.history_manager.peek_session_messages(sid) is None
        sample("empty")
        mw._load_session_from_record({"session_id": sid})
        qtbot.waitUntil(
            lambda: (
                mw._displayed_session_id == sid
                and not mw._loading_session
                and not mw._history_first_paint_gate().is_waiting
            ),
            timeout=10000,
        )
        workspace = Path(mw._current_workdir["UI测试项目"])
        assert workspace.is_dir() and workspace.resolve().is_relative_to(Path(ui_app["data_dir"]).resolve())
        qtbot.wait(2800)
        sample("idle")
        viewport = mw.chat_scroll_area.viewport()

        def ready_replies():
            return {
                idx
                for idx, batch in enumerate(mw._batch_cards)
                if batch
                and isinstance(batch[0].viewer, CodeWebViewer)
                and batch[0].viewer._is_js_ready
                and batch[0].is_layout_height_settled()
            }

        before = ready_replies()
        visible_before = {c["idx"] for c in _card_state(mw, viewport) if c["in_view"]}
        bar = mw.chat_scroll_area.verticalScrollBar()
        start = _slider_rect(bar).center()
        end = start - QPoint(0, 2)
        _slider_event(bar, QEvent.MouseButtonPress, start, Qt.LeftButton, Qt.LeftButton)
        assert bar.isSliderDown()
        try:
            for step in range(1, 33):
                pos = start - QPoint(0, round(2 * step / 32))
                _slider_event(bar, QEvent.MouseMove, pos, Qt.NoButton, Qt.LeftButton)
                qtbot.wait(4)
        finally:
            _slider_event(bar, QEvent.MouseButtonRelease, end, Qt.LeftButton, Qt.NoButton)
        released = perf_counter()
        visible = {c["idx"] for c in _card_state(mw, viewport) if c["in_view"] and c["role"] == "assistant"}
        landed = visible - visible_before
        assert landed and landed <= before and landed <= ready_replies(), (landed, before)
        checked_ms = (perf_counter() - released) * 1000
        print(f"[history-memory] landed={sorted(landed)} checked_after_release_ms={checked_ms:.2f}")
        qtbot.wait(1500)
        sample("after_drag")
    finally:
        _reset_to_empty_session(mw)
        win.restoreGeometry(old_geometry)


def test_held_history_thumb_stays_under_pointer_on_relayout(ui_app, qtbot):
    from PyQt5.QtCore import QEvent, Qt

    mw = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(mw)
    sid = _seed_history(mw, _make_messages(600, True), "thumb-range-change")
    mw._switch_to_session_by_id(sid)
    bar = mw.chat_scroll_area.verticalScrollBar()
    qtbot.waitUntil(lambda: not mw._loading_session and mw._history_drag_full and bar.maximum() > 0)
    old_card = mw._batch_cards[-1][0]
    qtbot.waitUntil(old_card.is_layout_height_settled, timeout=10000)
    limits = old_card.minimumHeight(), old_card.maximumHeight()
    window = ui_app["tm"]
    window_size = window.size()
    # 握住中心下方，确保重排后保留实际按住的点。
    offset = QPoint(0, 5)
    start = _slider_rect(bar).center() + offset
    grip = QPoint(start.x(), bar.height() * 3 // 4)
    global_grip = bar.mapToGlobal(grip)
    _slider_event(bar, QEvent.MouseButtonPress, start, Qt.LeftButton, Qt.LeftButton)
    try:
        _slider_event(bar, QEvent.MouseMove, grip, Qt.NoButton, Qt.LeftButton)
        assert bar.isSliderDown() and abs((_slider_rect(bar).center() + offset).y() - grip.y()) <= 3
        before = bar.maximum()
        # 屏外长回复异步落高/折叠；期间不再移动鼠标，增长和收缩都要保持握点。
        old_card.setFixedHeight(old_card.height() + 12000)
        qtbot.waitUntil(lambda: bar.maximum() > before + 10000)
        assert abs((_slider_rect(bar).center() + offset).y() - grip.y()) <= 3
        expanded_value = bar.value()
        old_card.setMinimumHeight(limits[0])
        old_card.setMaximumHeight(limits[1])
        qtbot.waitUntil(lambda: bar.maximum() < before + 2000)
        assert abs((_slider_rect(bar).center() + offset).y() - grip.y()) <= 3
        # 模拟晚于 rangeChanged 到达的旧滚动值，鼠标仍然按住且没有下一次 move。
        bar.setValue(expanded_value)
        assert abs((_slider_rect(bar).center() + offset).y() - grip.y()) <= 3
        track_height = bar.height()
        window.resize(window.width(), window.height() + 80)
        qtbot.waitUntil(lambda: bar.height() >= track_height + 40)
        assert abs(bar.mapToGlobal(_slider_rect(bar).center() + offset).y() - global_grip.y()) <= 3
        global_grip -= QPoint(0, 40)
        _slider_event(bar, QEvent.MouseMove, bar.mapFromGlobal(global_grip), Qt.NoButton, Qt.LeftButton)
        assert abs(bar.mapToGlobal(_slider_rect(bar).center() + offset).y() - global_grip.y()) <= 3
    finally:
        _slider_event(bar, QEvent.MouseButtonRelease, bar.mapFromGlobal(global_grip), Qt.LeftButton, Qt.NoButton)
        window.resize(window_size)
    qtbot.waitUntil(
        lambda: any(
            c["in_view"] and c["role"] == "assistant" and c["js_ready"]
            and mw._batch_cards[c["idx"]][0].is_layout_height_settled()
            for c in _card_state(mw, mw.chat_scroll_area.viewport())
        ),
        timeout=10000,
    )


def test_delete_round_in_virtual_history_keeps_neighbors(ui_app, qtbot):
    mw = ui_app["chat_window"]
    _reset_to_empty_session(mw)
    messages = _make_messages(100, False)
    sid = _seed_history(mw, messages, "delete-mid-history")
    mw._switch_to_session_by_id(sid)
    qtbot.waitUntil(lambda: not mw._loading_session and not mw._pending_lazy_cards)
    index = 92
    assert mw._restore_batch_ui(index)
    mw._delete_user_round(mw._batch_cards[index][0])
    assert len(mw._message_batch) == len(messages) - 2
    assert sum(bool(batch) for batch in mw._batch_cards) < 30
    for idx in (0, index - 2, index, len(mw._message_batch) - 2):
        if not mw._batch_cards[idx]:
            assert mw._restore_batch_ui(idx)
        card = mw._batch_cards[idx][0]
        assert card._message_index == idx
        assert card.get_plain_text().strip() == messages[idx if idx < index else idx + 2]["content"]


def test_drag_back_into_recycled_tall_reply(ui_app, qtbot, monkeypatch):
    from PyQt5 import sip
    from PyQt5.QtCore import QEvent, Qt
    from PyQt5.QtGui import QImage, QRegion
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    win, mw = ui_app["tm"], ui_app["chat_window"]
    win.showNormal()
    win.resize(1120, 760)
    _reset_to_empty_session(mw)
    messages = _make_messages(100, False)
    idx = 121
    messages[idx]["content"] = "## 长回复\n\n" + "再次阅读这一段文字。\n\n" * 180
    sid = _seed_history(mw, messages, "recycled-tall-reply")
    mw._switch_to_session_by_id(sid)
    qtbot.waitUntil(lambda: not mw._loading_session and not mw._pending_lazy_cards)
    bar = mw.chat_scroll_area.verticalScrollBar()
    assert mw._restore_batch_ui(idx)
    mw.chat_layout.activate()
    mw._mark_user_scroll_input()
    bar.setValue(mw._batch_cards[idx][0].y())
    def tall_reply_ready():
        cards = mw._batch_cards[idx]
        return bool(cards and cards[0].height() > 2 * bar.pageStep() and cards[0].is_layout_height_settled())

    qtbot.waitUntil(tall_reply_ready, timeout=10000)
    bar.setValue(bar.maximum())
    if mw._batch_cards[idx]:
        mw._unload_batch(idx, force=True)
    ph = mw._batch_placeholders[idx]
    qtbot.waitUntil(lambda: ph.isVisible() and ph.height() > 2 * bar.pageStep())

    handle = _slider_rect(bar)
    start = handle.center()
    travel = bar.height() - handle.height()
    desired = ph.y() + bar.pageStep()
    end = QPoint(start.x(), start.y() + round((desired - bar.value()) * travel / bar.maximum()))
    _slider_event(bar, QEvent.MouseButtonPress, start, Qt.LeftButton, Qt.LeftButton)
    assert bar.isSliderDown()
    _slider_event(bar, QEvent.MouseMove, end, Qt.NoButton, Qt.LeftButton)
    qtbot.wait(20)
    offset = bar.value() - ph.y()
    assert 0 < offset < ph.height() - bar.pageStep()
    visible = ph.visibleRegion().boundingRect()
    image = QImage(visible.size(), QImage.Format_ARGB32)
    image.fill(Qt.transparent)
    ph.render(image, QPoint(), QRegion(visible), QWidget.DrawChildren)
    pixels = image.constBits().asstring(image.byteCount())
    assert not any(pixels[3::4]), "占位沿用列表背景"
    # 将目标网页暂停在首次提交之前，验证可见遮罩覆盖真实的冷页面等待期。
    blocked = []
    render = CodeWebViewer._perform_update

    def hold_target(viewer):
        cards = mw._batch_cards[idx]
        if cards and cards[0].viewer is viewer and viewer.page().__dict__.get("_history_cover"):
            if viewer not in blocked:
                blocked.append(viewer)
        else:
            render(viewer)

    with monkeypatch.context() as patch:
        patch.setattr(CodeWebViewer, "_perform_update", hold_target)
        _slider_event(bar, QEvent.MouseButtonRelease, end, Qt.LeftButton, Qt.NoButton)
        qtbot.waitUntil(lambda: bool(blocked), timeout=10000)
        card = mw._batch_cards[idx][0]
        cover = blocked[0].page()._history_cover
        assert cover.isVisible()
        assert card.graphicsEffect() is None
        surface = blocked[0].focusProxy()
        if surface is not None:
            assert not surface.testAttribute(Qt.WA_AlwaysStackOnTop), "旧网页合成面不能覆盖遮罩"
        restore_stacking = cover._web_surface is not None
        box = cover.visibleRegion().boundingRect()
        assert box.height() > 0
        image = QImage(box.size(), QImage.Format_ARGB32)
        image.fill(Qt.transparent)
        cover.render(image, QPoint(), QRegion(box), QWidget.DrawChildren)
        pixels = image.constBits().asstring(image.byteCount())
        assert len(set(pixels[2::4])) == 1
        assert abs(bar.value() - card.y() - offset) <= 2
    render(blocked[0])
    qtbot.waitUntil(lambda: sip.isdeleted(cover), timeout=10000)
    if restore_stacking:
        assert surface.testAttribute(Qt.WA_AlwaysStackOnTop)
        remaining_styles = []
        blocked[0].page().runJavaScript(
            """document.head.querySelectorAll('style[id^="dfx-history-backdrop-"]').length""",
            remaining_styles.append,
        )
        qtbot.waitUntil(lambda: bool(remaining_styles))
        assert remaining_styles == [0]
    qtbot.waitUntil(lambda: bool(mw._batch_cards[idx] and mw._batch_cards[idx][0].is_layout_height_settled()))
    qtbot.wait(800)
    card = mw._batch_cards[idx][0]
    assert card.get_plain_text().strip() == messages[idx]["content"].strip()
    assert abs(bar.value() - card.y() - offset) <= 2
