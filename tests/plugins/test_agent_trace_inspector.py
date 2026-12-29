"""模型输入采集、字段检查与投影更新的回归测试。"""

import json
from importlib import import_module
from types import SimpleNamespace

import httpx
import pytest
from PyQt5.QtCore import Qt

from plugins.foundation.infra.dispatch import Event

from plugins.conversation_engine.core.conversation.backend import ChatBackend
from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker
from plugins.conversation_engine.registries.transport_registry import TransportRegistry
from plugins.agent_trace.ui.field_inspector import FieldInspector
from plugins.agent_trace.ui.trace_card import TraceCardWidget
from plugins.agent_trace.ui.trace_collector import TraceCollector


class Backend:
    model_input_captured = Event()
    messages_updated = Event()
    capture_model_input = ChatBackend.capture_model_input

    def __init__(self, messages):
        super().__init__()
        self.session = SimpleNamespace(session_id="s", messages=messages, system_prompt="")

    def get_current_session(self):
        return self.session


def subscribe(backend):
    def bind(slots):
        for name, cb in slots.items():
            if hasattr(backend, name):
                getattr(backend, name).connect(cb)

    return {"stream.subscribe": bind}


@pytest.mark.parametrize(
    ("protocol", "impl", "input_key"),
    [
        ("openai_chat", "OpenAIChatTransport", "messages"),
        ("openai_responses", "OpenAIResponsesTransport", "input"),
        ("anthropic_messages", "AnthropicMessagesTransport", "messages"),
    ],
)
def test_worker_captures_submitted_input(qapp, monkeypatch, protocol, impl, input_key):
    transport = getattr(import_module(f"plugins.system-transports.transports.{protocol}"), impl)()
    backend = Backend([])
    submitted = []
    client = SimpleNamespace(
        responses=SimpleNamespace(create=lambda **kw: submitted.append(kw) or []),
        chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: submitted.append(kw) or [])),
    )

    def post(_transport, request):
        submitted.append(json.loads(request.read()))
        return httpx.Response(200)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", post)
    monkeypatch.setattr(TransportRegistry.get_instance(), "resolve", lambda _id: transport)
    collector = TraceCollector()
    collector.attach(backend, None, subscribe(backend))

    def get_client(*, native=False):
        assert native == (protocol == "anthropic_messages")
        return None if native else client

    worker = SimpleNamespace(
        session_id="s",
        tool_executor=SimpleNamespace(_backend=backend),
        _get_http_client=get_client,
        _cap_max_output_tokens=lambda _m, v: v,
    )
    messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": "question"}]
    bound = OpenAIChatWorker._get_chat_transport(worker, protocol)
    stream = bound.create_stream(
        {"模型名称": "test-model", "API_URL": "https://example.invalid", "API_KEY": "unused"},
        messages,
        auth_headers={"Authorization": "ignored"},
        tools=[{"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}],
    )
    stream.close()
    name, _, sample = collector.latest_input
    assert name == protocol
    assert sample[input_key] == submitted[0][input_key]
    assert sample["tools"] == submitted[0]["tools"]
    assert sample["model"] == "test-model"
    assert "extra_headers" not in sample
    if protocol == "anthropic_messages":
        assert sample["system"] == submitted[0]["system"]
    elif protocol == "openai_responses":
        assert sample["instructions"] == submitted[0]["instructions"]
    submitted[0][input_key].clear()
    assert sample[input_key]
    backend.session.session_id = "next"
    backend.capture_model_input("s", protocol, {"messages": []})
    collector.refresh()
    assert collector.latest_input is None


def test_binary_capture_is_bounded_and_extra_body_override_wins(qapp):
    backend = Backend([])
    seen = []
    backend.model_input_captured.connect(lambda _sid, _protocol, sample: seen.append(sample))
    messages = [{"content": [{"url": "data:image/png;base64,abcdef"}, {"type": "base64", "data": "abcdef"}]}]
    backend.capture_model_input(
        "s", "chat", {"messages": [], "extra_body": {"messages": messages, "api_key": "unused"}}
    )
    assert set(seen[0]) == {"messages"}
    assert "abcdef" not in str(seen[0])
    assert messages[0]["content"][1]["data"] == "abcdef"


def test_fields_are_lazy_and_show_full_leaf(qapp):
    tree = FieldInspector()
    data = {"messages": [{"role": "user", "content": "a" * 1500} for _ in range(201)]}
    tree.set_fields(data, "input")
    root = tree._tree.topLevelItem(0)
    assert root.childCount() == 0
    root.setExpanded(True)
    assert root.childCount() == 101
    root.child(100).setExpanded(True)
    assert root.child(100).childCount() == 101
    first = root.child(0)
    first.setExpanded(True)
    leaf = first.child(1)
    tree._tree.setCurrentItem(leaf)
    assert tree._value.toPlainText() == "a" * 1500
    assert tree._path.text() == "input.messages[0].content"
    tree.set_fields(data, "input")
    assert tree._tree.currentItem() is leaf


def test_visible_list_detail_and_filters_follow_same_length_edit(qapp, qtbot):
    msg = {"role": "assistant", "content": "a" * 140 + "old", "token_usage": {"output": 8}}
    backend = Backend([msg])
    mw = SimpleNamespace(backend=backend, _window_id="inspect-edit")
    card = TraceCardWidget()
    qtbot.addWidget(card)
    card.show()
    card.set_context({"main_widget": mw, "capabilities": subscribe(backend)})
    assert card._turn_list.select_record(1)
    assert card._detail._page_text.toPlainText().endswith("old")
    msg["content"] = "a" * 140 + "new"
    msg["token_usage"]["output"] = 12
    backend.messages_updated.emit()
    qtbot.waitUntil(lambda: card._detail._page_text.toPlainText().endswith("new"), timeout=1000)
    assert card._turn_list._list.item(1).data(Qt.UserRole).tokens == 12
    card._turn_list.set_search("wanted")
    assert card._turn_list.shown_count == 0
    msg["content"] = "wanted"
    backend.messages_updated.emit()
    qtbot.waitUntil(lambda: card._turn_list.shown_count == 1, timeout=1000)
    card._input_btn.click()
    assert card._input_view._empty.isVisible()
    backend.capture_model_input("s", "openai_chat", {"messages": [{"content": "submitted"}]})
    assert card._input_view._text.toPlainText() == "submitted"


def test_trace_search_and_empty_filter_recovery(qtbot):
    backend = Backend([{"role": "user", "content": "alpha draft"}, {"role": "assistant", "content": "beta reply"}])
    mw = SimpleNamespace(backend=backend, _window_id="inspect-filter")
    card = TraceCardWidget()
    qtbot.addWidget(card)
    card.resize(980, 540)
    card.show()
    card.set_context({"main_widget": mw, "capabilities": subscribe(backend)})
    listing, search = card._turn_list, card._search_box
    search.setFocus()
    qtbot.keyClicks(search, "beta")
    assert listing.shown_count == 1
    search.actions()[-1].trigger()  # 放大镜和回车应打开同一详情。
    assert card._detail._page_text.toPlainText() == "beta reply"
    qtbot.keyClick(listing._list, Qt.Key_Escape)
    assert not search.text() and not listing._delegate._search_text
    assert listing.shown_count == listing.total_count

    user = next(b for b in listing._chip_group.buttons() if b.text() == "用户")
    qtbot.mouseClick(user, Qt.LeftButton)
    search.setFocus()
    qtbot.keyClicks(search, "beta")
    qtbot.keyClick(search, Qt.Key_Escape)
    assert user.isChecked() and listing.shown_count == 1 and not search.text()
    qtbot.keyClicks(search, "beta")
    listing.set_turn_filter(1)
    listing.set_time_range(100, 101)
    assert listing.shown_count == 0
    assert listing._empty_label.message.text() == "没有符合条件的记录"
    assert listing._empty_label.reset.isVisible()
    with qtbot.waitSignal(listing.timeRangeCleared), qtbot.waitSignal(listing.turnFilterChanged) as turn:
        qtbot.mouseClick(listing._empty_label.reset, Qt.LeftButton)
    assert turn.args == [0] and listing._all_chip.isChecked()
    assert not search.text() and not listing._empty_label.isVisible()
    assert listing.shown_count == listing.total_count
    listing.set_records([])
    assert listing._empty_label.message.text() == "暂无轨迹记录"
    assert not listing._empty_label.reset.isVisible()


def test_snapshot_reuses_equal_prefix_and_rechecks_edits(qapp, monkeypatch):
    from copy import deepcopy

    messages = [
        {"role": "user", "content": "提问"},
        {"role": "assistant", "tool_calls": [{"id": "a", "function": {"name": "read", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "a", "content": "完成"},
        *[{"role": "assistant", "content": str(i)} for i in range(12)],
    ]
    backend = Backend(messages)
    collector = TraceCollector()
    collector._bound_backend = backend
    collector.refresh()
    projected = []
    original = collector._project_messages

    def record(batch, *args, **kwargs):
        projected.append(len(batch))
        return original(batch, *args, **kwargs)

    monkeypatch.setattr(collector, "_project_messages", record)
    snapshot = backend.session.messages = deepcopy(messages)
    snapshot.append({"role": "tool", "tool_call_id": "a", "content": "追加结果"})
    # 旧列表仍可能被调用方改写。尾部工具应匹配本次快照的调用信息。
    messages[1]["tool_calls"][0]["function"]["name"] = "stale"
    collector.refresh()
    assert projected[-1] < len(snapshot)
    assert collector.records[-1].label == "read"
    assert collector.records == original(snapshot)

    snapshot[1]["tool_calls"][0]["function"]["name"] = "edit"
    collector.refresh()
    assert projected[-1] == len(snapshot)
    assert collector.records[3].label == collector.records[-1].label == "edit"

    collector._on_tool_result_received("a", "edit", {}, {"success": False})
    assert collector.records[3].is_error
    assert collector.records == original(snapshot)


def test_snapshot_tail_keeps_offloaded_args_and_handles_system_changes(qapp):
    reads = []

    def extras(indices):
        reads.append(indices)
        return {i: {"arguments": {"n": i}} for i in indices}

    history: list[dict] = [{"role": "user", "content": str(i)} for i in range(10)]
    history.append({"role": "tool", "content": "结果", "tool_call_id": "a", "_x_idx": 10})
    backend = Backend(history)
    collector = TraceCollector()
    collector._bound_backend = backend
    collector._caps = {"session.read": lambda session_id: {"session_id": session_id, "extras": extras}}
    collector.refresh()
    old = collector.records[-1]
    backend.session.messages = [dict(m) for m in history]
    backend.session.messages.append({"role": "tool", "content": "结果", "tool_call_id": "b", "_x_idx": 11})
    collector.refresh()
    assert collector.records[-2] is old and json.loads(old.meta["arguments"]) == {"n": 10}
    assert json.loads(collector.records[-1].meta["arguments"]) == {"n": 11}
    assert reads == [[10], [11]]

    backend.session.messages.append({"role": "system", "content": "提示词"})
    collector.refresh()
    assert collector.records[0].source != "session.system_prompt"
    backend.session.messages[-1] = {"role": "assistant", "content": "结束"}
    collector.refresh()
    assert collector.records[0].source == "session.system_prompt"


def test_historical_tool_call_pairing_and_missing_args():
    collector = TraceCollector()
    messages = [
        {"role": "assistant", "tool_calls": [{"id": "a", "function": {"name": "read", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "a", "content": "denied", "success": False},
        {"role": "tool", "tool_call_id": "b", "content": "result only"},
    ]
    _, _, paired, orphan = collector._project_messages(messages)
    assert (paired.label, paired.meta["arguments"], paired.meta["result"], paired.is_error) == (
        "read",
        "{}",
        "denied",
        True,
    )
    assert "arguments" not in orphan.meta
    assert orphan.raw == "result only"


def test_tool_tabs_fit_scaled_labels_and_open_the_right_page(qapp, qtbot):
    from PyQt5.QtGui import QFontMetrics

    from plugins.agent_trace.ui.detail_panel import DetailPanel
    from plugins.agent_trace.ui.trace_models import ThemePalette

    panel = DetailPanel()
    qtbot.addWidget(panel)
    panel.resize(415, 420)
    panel.set_palette(ThemePalette(font_family="Microsoft YaHei UI", font_px=22))
    records = TraceCollector()._project_messages(
        [{"role": "tool", "name": "webfetch", "content": "返回正文", "arguments": {"url": "example"}}]
    )
    panel.select_from(records, 1)
    panel.show()
    qapp.processEvents()
    bar = panel._segmented
    assert [bar.tabText(i) for i in range(bar.count())] == ["结果", "入参", "字段", "耗时"]
    for i, key in enumerate(["response", "request", "fields", "timing"]):
        rect = bar.tabRect(i)
        assert rect.width() >= QFontMetrics(bar._font).horizontalAdvance(bar.tabText(i)) + 20
        qtbot.mouseClick(bar, Qt.LeftButton, pos=rect.center())
        assert panel._active_tab == key


def test_stream_preview_updates_without_reprojecting_history(qapp):
    backend = Backend([{"role": "user", "content": "问"}])
    c = TraceCollector()
    c.attach(backend, None, subscribe(backend))
    updates = []
    c.recordsUpdated.connect(lambda *args: updates.append(args))
    c._on_stream_started()
    c._on_stream_chunk("a" * 180)
    c._on_stream_chunk("b" * 20)
    assert c.tail[-1].preview == "a" * 120 + "b" * 20
    assert updates == []
    backend.session.messages.append({"role": "assistant", "content": "完整回答"})
    c.refresh()
    assert not c.tail
    assert c.records[-1].raw == "完整回答"


def test_navigation_opens_tool_schema_and_clears_on_switch(qapp, qtbot):
    from plugins.agent_trace.ui.request_inspector import RequestInspector

    view = RequestInspector()
    qtbot.addWidget(view)
    view.set_sample(("openai_chat", 1, {"model": "m", "tools": [{"function": {"name": "read", "parameters": {}}}]}))
    assert view._title.text() == "read"
    assert '"parameters"' in view._text.toPlainText()
    view._tabs.setCurrentIndex(1)
    assert view._fields._tree.topLevelItem(0).text(0) == "function"
    view.set_sample(None)
    assert view._nav.topLevelItemCount() == 0
    assert view._text.toPlainText() == ""


@pytest.mark.parametrize("tab", [0, 1], ids=["content", "fields"])
def test_new_requests_leave_open_reader_in_place(qapp, qtbot, tab):
    from PyQt5.QtGui import QTextCursor

    backend = Backend([])
    mw = SimpleNamespace(backend=backend, _window_id=f"inspect-stream-{tab}")
    card = TraceCardWidget()
    qtbot.addWidget(card)
    card.show()
    card.set_context({"main_widget": mw, "capabilities": subscribe(backend)})
    card._input_btn.click()
    view = card._input_view
    messages = [{"role": "system", "content": "keep this line\n" * 200}, {"role": "user", "content": "first"}]
    backend.capture_model_input("s", "openai_chat", {"messages": messages})
    group = view._nav.topLevelItem(0)
    system = group.child(0)
    view._nav.setCurrentItem(system)
    view._tabs.setCurrentIndex(tab)
    editor = view._fields._value if tab else view._text
    field = view._fields._tree.currentItem()
    cursor = editor.textCursor()
    cursor.setPosition(0)
    cursor.setPosition(4, QTextCursor.KeepAnchor)
    editor.setTextCursor(cursor)
    scroll = editor.verticalScrollBar()
    scroll.setValue(scroll.maximum() // 2)
    pos = scroll.value()

    for content in ("intermediate", "latest"):
        messages = [*messages, {"role": "user", "content": content}]
        backend.capture_model_input("s", "openai_chat", {"messages": messages})
        card._refresh_input()
        qapp.processEvents()
        assert group.childCount() == len(messages)
        assert group.child(len(messages) - 1).value["content"] == content
        assert view._nav.currentItem() is system
        assert group.isExpanded()
        assert editor.textCursor().selectedText() == "keep"
        assert scroll.value() == pos
        if tab:
            assert view._fields._tree.currentItem() is field

    # 裁剪前缀后，仍保留正在读的不可变条目，并明确标记它来自旧请求。
    backend.capture_model_input("s", "openai_chat", {"messages": messages[1:]})
    assert group.childCount() == len(messages) - 1
    assert view._active is view._history_item
    assert "历史请求" in view._source.text()
    assert editor.textCursor().selectedText() == "keep"
    assert scroll.value() == pos
    if tab:
        assert view._fields._tree.currentItem() is field
        assert view._fields._path.text() == "历史请求 · messages[0].content"
    view._nav.setCurrentItem(group.child(group.childCount() - 1))
    assert view._history_item is None
    assert view._tabs.currentIndex() == tab
    assert editor.toPlainText() == "latest"


def test_switch_window_or_reopen_releases_pinned_request(qapp, qtbot):
    card = TraceCardWidget()
    qtbot.addWidget(card)
    card.show()

    def context(name):
        backend = Backend([])
        mw = SimpleNamespace(backend=backend, _window_id=name)
        return backend, {"main_widget": mw, "capabilities": subscribe(backend)}

    def capture(backend, content):
        backend.capture_model_input("s", "openai_chat", {"messages": [{"role": "user", "content": content}]})

    a, ctx_a = context("inspect-pin-a")
    b, ctx_b = context("inspect-pin-b")
    card.set_context(ctx_a)
    card._input_btn.click()
    view = card._input_view
    capture(a, "A1")
    card.set_context(ctx_b)
    capture(b, "B1")
    capture(b, "B2")
    assert view._text.toPlainText() == "B1"
    card.set_context(ctx_a)
    assert view._text.toPlainText() == "A1"
    assert view._history_item is None
    capture(a, "A2")
    card._list_btn.click()
    assert view._sample is None and view._history_item is None
    card._input_btn.click()
    assert view._text.toPlainText() == "A2"
    capture(a, "A3")
    a.session.session_id = "next-session"
    card._collector.refresh()
    assert view._empty.isVisible()
    assert view._sample is None and view._history_item is None


def test_request_reorder_keeps_fields_and_lazy_pages_live(qapp, qtbot):
    from plugins.agent_trace.ui.request_inspector import RequestInspector

    view = RequestInspector()
    view.PAGE = 2
    qtbot.addWidget(view)
    tools = [{"type": "function", "function": {"name": f"t{i}", "parameters": {"type": "object"}}} for i in range(5)]
    view.set_sample(("openai_chat", 1, {"tools": tools}))
    group = view._nav.topLevelItem(0)
    view._nav.setCurrentItem(group.more)
    chosen = group.child(3)
    view._nav.setCurrentItem(chosen)
    view._tabs.setCurrentIndex(1)
    fn = view._fields._tree.topLevelItem(1)
    fn.setExpanded(True)
    name = fn.child(0)
    view._fields._tree.setCurrentItem(name)
    view.set_sample(("openai_chat", 2, {"tools": [*tools[:2], tools[4], tools[2], tools[3], {"name": "new"}]}))
    assert view._source.text() == "tools[4]"
    assert group.isExpanded()
    assert view._fields._tree.currentItem() is name
    assert view._fields._path.text() == "tools[4].function.name"
    assert view._fields._value.toPlainText() == "t3"
    assert group.child(5).value["name"] == "new"
    assert view._history_item is None
