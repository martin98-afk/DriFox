"""通过统一会话结束信号、插件池和真实输入框验证推荐。"""

from pathlib import Path
from threading import Event

import pytest
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QInputMethodEvent, QKeyEvent
from PyQt5.QtWidgets import QApplication

from tests.ui.test_unified_session_flow import flow  # noqa: F401


pytestmark = pytest.mark.ui


@pytest.fixture()
def suggestions(flow, monkeypatch, request, tmp_path):
    from plugins.session_backend.services.clients import by_scope
    from plugins.extension_host.managers.plugin_config_store import PluginConfigStore
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    mw, backend = flow["mw"], flow["backend"]
    flow["tm"].resize(1140, 800)
    area = mw.input_area
    area.clear()
    area._suggestion_hint = True
    calls = []
    response = ""

    release = Event()
    release.set()
    request.addfinalizer(release.set)

    def complete(client, **kwargs):
        calls.append(kwargs)
        if release.wait(timeout=5):
            return response
        return ""

    monkeypatch.setattr("plugins.foundation.utils.http_client.build_openai_client", lambda **kw: object())
    monkeypatch.setattr("plugins.foundation.utils.http_client.chat_completion_text", complete)
    config = {"模型名称": "session-model", "API_URL": "https://model.invalid"}
    monkeypatch.setattr(backend, "_get_session_model_config", lambda sid: config)
    client = by_scope(mw._window_id)
    monkeypatch.setattr(PluginConfigStore, "_path", lambda self, name: tmp_path / name / "config.json")
    monkeypatch.setattr(client, "_resolve_model_config_by_query", lambda query, **kw: {**config, "模型名称": query})
    session = mw.session_manager.create_new_session()
    mw.session_manager.set_current_session(session)
    sid = session.session_id
    flow["seeded"].add(sid)
    messages = [{"role": "user", "content": "算法"}, {"role": "assistant", "content": "请继续"}]
    mw.backend.edit_session(session, "replace_messages", messages=messages)
    assert backend.get_current_session().messages == session.messages
    assert [row["content"] for row in session.messages] == ["算法", "请继续"]
    mw.history_manager.save_session(messages=session.messages, title="模型推荐", session_id=sid, project="UI测试项目")
    mw.history_manager.flush()
    mw._display_current_session()
    mw.backend.bind_ui_session(sid, session)
    registry = UIPluginRegistry.get_instance()
    name = "system-follow-up"
    assert registry.load_plugin(name, Path(__file__).resolve().parents[2] / "plugins" / name)
    request.addfinalizer(lambda: registry.unload_plugin(name))

    def reply(prediction="把这两种方案的耗时也对比一下"):
        nonlocal response
        response = prediction
        assert backend.send_message_to_engine("对比这两种方案")
        engine = flow["engines"][sid]
        answer = "两种方案都能工作，第二种占用更少内存。"
        engine.emit("content_received", answer)
        engine.emit(
            "messages_updated",
            [*session.messages, {"role": "user", "content": "对比这两种方案"}, {"role": "assistant", "content": answer}],
        )
        assert backend.get_current_session().messages[-1]["content"] == session.messages[-1]["content"] == answer
        engine.emit("stream_finished", answer)
        return engine, answer

    return area, calls, release, registry, reply


@pytest.mark.parametrize("model", ["", "provider:mini"])
def test_follow_up_after_successful_reply(flow, suggestions, ui_capture, model):
    from plugins.extension_host.managers.plugin_config_store import PluginConfigStore

    mw, qtbot = flow["mw"], flow["qtbot"]
    area, calls, _, _, reply = suggestions
    assert PluginConfigStore().set_values("system-follow-up", {"follow_up_model": model})
    engine, answer = reply()
    qtbot.waitUntil(lambda: bool(area._suggestion_text), timeout=5000)
    assert len(calls) == 1 and calls[0]["model"] == (model or "session-model")
    messages = calls[0]["messages"]
    assert messages[-2] == {"role": "assistant", "content": answer}
    assert [row["role"] for row in messages] == ["system", "user", "assistant", "user", "assistant", "user"]
    assert "suggestion" in messages[-1]["content"]
    assert calls[0]["max_tokens"] == 1536  # 包含仅服务端可见的推理用量
    assert area.toPlainText() == ""
    ui_capture(mw._input_card, "suggestion")
    qtbot.keyClick(area, Qt.Key_Tab)
    assert area.toPlainText() == "把这两种方案的耗时也对比一下"
    assert area.textCursor().atEnd() and len(engine.sent) == 1
    ui_capture(mw._input_card, "accepted")
    area.undo()
    assert area.document().isEmpty() and area._suggestion_text == "把这两种方案的耗时也对比一下"
    assert len(calls) == 1


def test_follow_up_lifecycle_and_keys(flow, suggestions, qtbot):
    area, calls, release, registry, reply = suggestions
    release.clear()
    reply()
    qtbot.waitUntil(lambda: len(calls) == 1)
    area.insertPlainText("自己的输入")
    release.set()
    qtbot.waitUntil(lambda: bool(area._suggestion_candidate))
    assert not area._suggestion_text and area.toPlainText() == "自己的输入"
    area.clear()
    assert area._suggestion_text == "把这两种方案的耗时也对比一下"

    for key in (Qt.Key_Right, Qt.Key_Return, Qt.Key_Escape):
        engine, _ = reply()
        qtbot.waitUntil(lambda: bool(area._suggestion_text))
        before = len(engine.sent)
        text = area._suggestion_text
        qtbot.keyPress(area, key)
        if key == Qt.Key_Return:
            QApplication.sendEvent(area, QKeyEvent(QEvent.KeyPress, key, Qt.NoModifier, "\r", True))
        qtbot.keyRelease(area, key)
        assert not area._suggestion_text
        assert area.toPlainText() == ("" if key == Qt.Key_Escape else text)
        assert len(engine.sent) == before
        area.clear()

    reply()
    qtbot.waitUntil(lambda: bool(area._suggestion_text))
    QApplication.sendEvent(area, QInputMethodEvent("ni", []))
    assert not area._suggestion_text
    QApplication.sendEvent(area, QInputMethodEvent("", []))
    assert area._suggestion_text
    reply()
    qtbot.waitUntil(lambda: bool(area._suggestion_text))
    assert registry.unload_plugin("system-follow-up")
    assert not area._suggestion_text and area.placeholderText()
    assert registry.load_plugin("system-follow-up", Path(__file__).resolve().parents[2] / "plugins/system-follow-up")
    reply()
    qtbot.waitUntil(lambda: bool(area._suggestion_text))
    assert len(calls) == 7
    flow["tm"].enter_new_chat()
    assert not area._suggestion_text and area.placeholderText()


def test_restore_same_suggestion_after_draft_deleted(flow, suggestions, qtbot, ui_capture):
    area, calls, _, registry, reply = suggestions
    text = "再对比一下执行耗时"
    reply(text)
    qtbot.waitUntil(lambda: area._suggestion_text == text)
    area.insertPlainText("草稿")
    ui_capture(flow["mw"]._input_card, "draft")
    assert not area._suggestion_text and area._suggestion_layout is None
    qtbot.keyClick(area, Qt.Key_Backspace)
    assert not area._suggestion_text
    qtbot.keyClick(area, Qt.Key_Backspace)
    assert area._suggestion_text == text and area._suggestion_layout is not None
    assert area.document().isEmpty() and not area.placeholderText()
    ui_capture(flow["mw"]._input_card, "restored")
    qtbot.keyClick(area, Qt.Key_Tab)
    assert area.toPlainText() == text
    area.selectAll()
    qtbot.keyClick(area, Qt.Key_Delete)
    assert area._suggestion_text == text and len(calls) == 1
    qtbot.keyClick(area, Qt.Key_Escape)
    area.insertPlainText("不再恢复")
    area.clear()
    assert not area._suggestion_text and area.placeholderText()

    reply(text)
    qtbot.waitUntil(lambda: area._suggestion_text == text)
    area.insertPlainText("卸载前")
    assert registry.unload_plugin("system-follow-up")
    area.clear()
    assert not area._suggestion_text and area.placeholderText()


def test_draft_deleted_before_result_and_new_turn_invalidates_cache(suggestions, qtbot):
    area, calls, release, _, reply = suggestions
    release.clear()
    reply("把性能也测一下")
    qtbot.waitUntil(lambda: len(calls) == 1)
    area.insertPlainText("临时想法")
    area.clear()
    release.set()
    qtbot.waitUntil(lambda: area._suggestion_text == "把性能也测一下")
    area.insertPlainText("新消息")
    area.toggle_send_button(False)
    area.clear()
    area.toggle_send_button(True)
    assert not area._suggestion_text and area._suggestion_close is None
    assert len(calls) == 1


def test_follow_up_respects_existing_input(flow, suggestions, qtbot):
    area, calls, _, _, reply = suggestions
    mw = flow["mw"]
    area.insertPlainText("已经准备好的草稿")
    reply()
    qtbot.wait(100)
    assert not calls and area.toPlainText() == "已经准备好的草稿"
    area.clear()
    mw._add_attachment("example.png")
    try:
        reply()
        qtbot.wait(100)
        assert not calls and not area._suggestion_text
    finally:
        mw._clear_attachments()
    reply()
    qtbot.waitUntil(lambda: bool(area._suggestion_text))
    mw._add_attachment("example.png")
    assert not area._suggestion_text
    mw._clear_attachments()


def test_follow_up_wraps_before_acceptance(suggestions, qtbot, ui_capture, flow):
    area, _, _, _, reply = suggestions
    text = "把两种方案的执行耗时和内存峰值放在同一张表里，补上运行环境、样本量和误差范围，再标出差异最大的场景。"
    reply(text)
    qtbot.waitUntil(lambda: bool(area._suggestion_text))
    assert area._suggestion_text == text
    assert area._suggestion_layout.lineCount() > 1
    assert area._suggestion_layout.boundingRect().bottom() <= area.viewport().height()
    ui_capture(flow["mw"]._input_card, "wrapped")
    qtbot.keyClick(area, Qt.Key_Tab)
    assert area.toPlainText() == text
    area.clear()


def _open_history(flow, sid):
    from tests.ui.test_unified_session_flow import _seed_session

    mw = flow["mw"]
    messages = [{"role": "user", "content": "比较内存"}, {"role": "assistant", "content": "A 占用较低。"}]
    _seed_session(mw, sid, "之前的对话", messages)
    flow["seeded"].add(sid)
    mw._switch_to_session_by_id(sid)
    flow["qtbot"].waitUntil(lambda: mw._current_session_id == sid)


def test_catch_up_restores_cached_prediction_and_remembers_escape(flow, suggestions, qtbot):
    mw = flow["mw"]
    area, calls, _, _, reply = suggestions
    sid = mw._current_session_id
    reply('{"suggestion":"再对比执行耗时","confidence_score":0.93}')
    qtbot.waitUntil(lambda: area._suggestion_text == "再对比执行耗时")
    _open_history(flow, "ui-predict-history")
    qtbot.waitUntil(lambda: area._suggestion_text == "再对比执行耗时")
    assert len(calls) == 2 and calls[1]["messages"][-2]["content"] == "A 占用较低。"
    qtbot.keyClick(area, Qt.Key_Escape)
    mw._switch_to_session_by_id(sid)
    qtbot.waitUntil(lambda: area._suggestion_text == "再对比执行耗时")
    assert len(calls) == 2
    mw._switch_to_session_by_id("ui-predict-history")
    qtbot.wait(850)
    assert not area._suggestion_text and len(calls) == 2


def test_switch_during_prediction_keeps_request_and_restores_cache(flow, suggestions, qtbot, monkeypatch):
    import json

    from plugins.model_backend.contracts.request_control import current_request

    area, calls, release, _, reply = suggestions
    controls = []
    counter = [0]

    def delayed(client, **kwargs):
        calls.append(kwargs)
        idx = counter[0]
        counter[0] += 1
        controls.append(current_request())
        release.wait(timeout=4)
        is_main_ctx = "对比这两种方案" in str(kwargs["messages"])
        text = "主会话A建议" if is_main_ctx else "其他会话建议"
        return json.dumps({"suggestion": text}, ensure_ascii=False)

    monkeypatch.setattr("plugins.foundation.utils.http_client.chat_completion_text", delayed)
    mw = flow["mw"]
    sid_a = mw._current_session_id
    release.clear()
    reply()
    qtbot.waitUntil(lambda: len(controls) == 1)

    # 生成途中切去另一会话：在途请求不能被取消。
    _open_history(flow, "ui-predict-switch-b")
    assert mw._current_session_id == "ui-predict-switch-b"
    assert not controls[0].cancelled(), "生成途中切会话不得取消正在运行的预测请求"

    # A 的结果回来后用户已经不在 A：绝不能在这条框里飘出 A 的建议。
    release.set()
    qtbot.waitUntil(lambda: len(calls) >= 2, timeout=4000)
    qtbot.wait(300)
    assert area._suggestion_text != "主会话A建议"

    mw._switch_to_session_by_id(sid_a)
    qtbot.waitUntil(lambda: mw._current_session_id == sid_a)
    calls_before_back = len(calls)
    qtbot.waitUntil(lambda: area._suggestion_text == "主会话A建议", timeout=3000)
    # 命中缓存直接展示后不再额外起一次补算请求
    qtbot.wait(200)
    assert len(calls) == calls_before_back
    assert not controls[0].cancelled()


def test_follow_up_switch_blocks_new_and_history_requests(flow, suggestions, qtbot, monkeypatch):
    import json

    from plugins.extension_host.contracts.plugin_config import parse_config_schema
    from plugins.extension_host.registries.plugin_config_registry import PluginConfigRegistry
    from plugins.qt_frontend.widgets.cards.settings.plugin_config_form import PluginConfigForm

    area, calls, _, _, reply = suggestions
    name = "system-follow-up"
    manifest = Path(__file__).resolve().parents[2] / "plugins" / name / ".drifox-plugin/plugin.json"
    registry = PluginConfigRegistry()
    registry.register(parse_config_schema(name, json.loads(manifest.read_text())["config_schema"]))
    monkeypatch.setattr(PluginConfigRegistry, "get_instance", lambda: registry)
    form = PluginConfigForm(name)
    qtbot.addWidget(form)
    switch = form._rows["follow_up_enabled"]
    assert switch.isChecked()
    switch.setChecked(False)
    reply()
    qtbot.wait(300)
    _open_history(flow, "ui-predict-off")
    qtbot.wait(850)
    assert not calls and not area._suggestion_text
    switch.setChecked(True)
    _open_history(flow, "ui-predict-on")
    qtbot.waitUntil(lambda: bool(area._suggestion_text))
    switch.setChecked(False)
    qtbot.waitUntil(lambda: not area._suggestion_text)
    assert len(calls) == 1


def test_history_prediction_opt_out_does_not_disable_live(flow, suggestions, qtbot):
    from plugins.extension_host.managers.plugin_config_store import PluginConfigStore

    area, calls, _, _, reply = suggestions
    assert PluginConfigStore().set_values("system-follow-up", {"follow_up_catch_up": False})
    reply()
    qtbot.waitUntil(lambda: bool(area._suggestion_text))
    _open_history(flow, "ui-predict-skip")
    qtbot.wait(850)
    assert not area._suggestion_text and len(calls) == 1


def test_cached_recommendation_can_resume_under_restored_draft(flow, suggestions, qtbot):
    mw = flow["mw"]
    area, calls, _, _, reply = suggestions
    sid = mw._current_session_id
    reply('{"suggestion":"比较耗时"}')
    qtbot.waitUntil(lambda: area._suggestion_text == "比较耗时")
    area.insertPlainText("自己的草稿")
    _open_history(flow, "ui-predict-draft")
    mw._switch_to_session_by_id(sid)
    qtbot.waitUntil(lambda: area._suggestion_candidate == "比较耗时")
    assert area.toPlainText() == "自己的草稿" and not area._suggestion_text
    area.clear()
    assert area._suggestion_text == "比较耗时" and len(calls) == 1


def _follow_up_controller():
    import sys

    for mod in list(sys.modules.values()):
        p = getattr(mod, "__file__", "") or ""
        if p.replace("\\", "/").endswith("plugins/system-follow-up/ui/__init__.py"):
            c = getattr(mod, "_controller", None)
            if c is not None:
                return c
    raise AssertionError("未找到已加载的 system-follow-up 控制器")


def test_background_session_finishes_while_user_in_another_session_prefetches_cache(flow, suggestions, qtbot, monkeypatch):
    """后台会话完成回复时：悄悄预生成缓存，不动当前输入框；切过去秒显、不重调模型。"""
    import json

    from tests.ui.test_unified_session_flow import _seed_session

    mw = flow["mw"]
    area, _fixture_calls, _, _, _reply = suggestions
    bg_sid = "ui-bg-session-prefetch"
    bg_draft = "后台日志定位完成，是连接池未释放导致的持续堆积，重启后已恢复稳定，下一步建议做压测回归。"
    bg_messages = [
        {"role": "user", "content": "查一下后台日志异常根因"},
        {"role": "assistant", "content": bg_draft},
    ]
    _seed_session(mw, bg_sid, "后台压测排查", bg_messages)
    flow["seeded"].add(bg_sid)
    controller = _follow_up_controller()
    orig_read = controller._read_session_messages
    controller._read_session_messages = lambda sid, wid: (
        list(bg_messages) if sid == bg_sid else orig_read(sid, wid)
    )
    bg_text = "直接做一轮压测回归验证"
    model_calls = []

    def fake_http(client, **kw):
        model_calls.append(kw)
        return json.dumps({"suggestion": bg_text}, ensure_ascii=False)

    monkeypatch.setattr("plugins.foundation.utils.http_client.chat_completion_text", fake_http)

    try:
        fg_sid = mw._current_session_id
        controller._on_backend_session_event(
            bg_sid, "stream_finished", mw._window_id, {"response": bg_draft}
        )
        qtbot.waitUntil(lambda: len(model_calls) >= 1, timeout=5000)
        # 等后台生成结果写入本控制器缓存
        qtbot.waitUntil(lambda: bool(controller._cache.get(bg_sid, (None, ""))[1]), timeout=3000)
        assert mw._current_session_id == fg_sid
        assert area._suggestion_text == "", "后台会话完成的影子推荐不能漂到别的会话输入框"
        assert len(model_calls) == 1

        # 切到该后台会话：预生成缓存的 key 与终态历史一致，应 0 次新发模型调用直接恢复展示。
        calls_before_switch = len(model_calls)
        mw._switch_to_session_by_id(bg_sid)
        qtbot.waitUntil(lambda: mw._current_session_id == bg_sid, timeout=4000)
        qtbot.waitUntil(lambda: area._suggestion_text == bg_text, timeout=2000)
        qtbot.wait(300)
        assert len(model_calls) == calls_before_switch
    finally:
        controller._read_session_messages = orig_read


def test_bus_turn_ended_triggers_background_prefetch_and_stream_started_cancels_stale(flow, suggestions, qtbot, monkeypatch):
    """真实 UI 总线的 session:turn_ended 触发后台预生成落缓存；同会话新轮 stream_started 取消陈旧在途。"""

    import json

    from plugins.foundation.infra.ui_event_bus import UIEventBus
    from tests.ui.test_unified_session_flow import _seed_session

    mw = flow["mw"]
    area, calls, release, _, reply = suggestions
    controller = _follow_up_controller()

    # 1) 用户在会话内开始新一轮：作废旧在途预测，迟到结果不许抢新建议位置。
    release.clear()
    reply()
    qtbot.waitUntil(lambda: len(calls) == 1, timeout=5000)
    assert controller._inflight, "回复后应有正在计算的推荐任务"
    controller._on_backend_session_event(mw._current_session_id, "stream_started", mw._window_id, {})
    assert list(controller._inflight) == [], "同会话新轮 stream_started 必须作废旧在途预测"
    release.set()
    mw._is_streaming = False
    area.toggle_send_button(True)
    area.clear()

    # 2) 在非当前会话上发布真实 session:turn_ended 成功事件：后台必须触发一次预生成并写入该 sid 缓存。
    bg_sid = "ui-bg-bus-event-prefetch"
    bg_draft = "分页接口的游标越界已经修好，补上了回归测试，准备合并到主分支。"
    bg_messages = [
        {"role": "user", "content": "修复游标分页越界"},
        {"role": "assistant", "content": bg_draft},
    ]
    _seed_session(mw, bg_sid, "游标修复", bg_messages)
    flow["seeded"].add(bg_sid)
    orig_read = controller._read_session_messages
    controller._read_session_messages = lambda s, w: list(bg_messages) if s == bg_sid else orig_read(s, w)

    extra_model_calls = []

    def fake_http(client, **kw):
        extra_model_calls.append(kw)
        return json.dumps({"suggestion": "合并这个分支并推送到远端"}, ensure_ascii=False)

    monkeypatch.setattr("plugins.foundation.utils.http_client.chat_completion_text", fake_http)
    try:
        fg_sid = mw._current_session_id
        UIEventBus.get_instance().publish(
            "session:turn_ended",
            session_id=bg_sid,
            turn_id="t-bg-bus",
            reason="completed",
            ok=True,
            window_id="",
        )
        qtbot.waitUntil(lambda: bool(controller._cache.get(bg_sid, (None, ""))[1]), timeout=4000)
        assert len(extra_model_calls) == 1
        # 前台停留在原会话，后台预生成绝不能把 input.suggest 画到前台输入框上
        assert mw._current_session_id == fg_sid
        assert area._suggestion_text == ""
    finally:
        controller._read_session_messages = orig_read


def test_input_suggest_targets_owning_window_input_only(qtbot, monkeypatch):
    """input.suggest 按 window_id 定位输入框：池绑定在另一个窗口时，也只操作目标窗口自己的输入框。"""
    from PyQt5.QtWidgets import QTextEdit, QWidget
    from unittest import mock

    import plugins.qt_frontend.capabilities.ui_core as ui_core_mod
    from plugins.qt_frontend.capabilities.ui_core import _input_suggest

    class TextAreaWidget(QTextEdit):
        def __init__(self):
            super().__init__()
            self._suggestion_close = None
            self._suggestion_candidate = ""
            self._suggestion_text = ""

        def can_suggest(self, allow_draft=False):
            return allow_draft or self.document().isEmpty()

        def dismiss_suggestion(self):
            pass

        def set_suggestion_text(self, text):
            self._suggestion_candidate = text
            self._suggestion_text = text

    class Win(QWidget):
        def __init__(self, wid, sid):
            super().__init__()
            self._window_id = wid
            self._current_session_id = sid
            self._is_destroyed = False
            self._attachments = []
            self.backend = None
            self.input_area = TextAreaWidget()

        def closeEvent(self, event):
            event.accept()

    class DummyBound:
        def __init__(self, _ctx, _cap, cleanup):
            self._cleanup = cleanup

        def _run(self):
            if self._cleanup is not None:
                fn, self._cleanup = self._cleanup, None
                fn()

        @property
        def close(self):
            return self._run

    class Ctx:
        registry = object()
        plugin = "test-isolation"
        surface = "ui"
        scope = None
        check_access = None

    win_a, win_b = Win("win-A", "sess-A"), Win("win-B", "sess-B")
    qtbot.addWidget(win_a)
    qtbot.addWidget(win_b)
    win_a.resize(300, 200)
    win_b.resize(300, 200)
    win_a.show()
    win_b.show()
    qtbot.wait(30)
    area_a, area_b = win_a.input_area, win_b.input_area

    monkeypatch.setattr(ui_core_mod, "_resolve_window_by_id", lambda wid: {"win-A": win_a, "win-B": win_b}.get(wid))
    # BoundResource 在被测函数里是延迟 import，因此替换注入模块上的名字即可
    import drifox_zero.capabilities.injection as inj_mod

    monkeypatch.setattr(inj_mod, "BoundResource", DummyBound)
    begin_on_a = _input_suggest(win_a, Ctx())

    show_b = begin_on_a(window_id="win-B", session_id="sess-B")
    assert show_b is not None
    assert show_b("会话B推荐")
    assert area_b._suggestion_text == "会话B推荐"
    assert area_a._suggestion_text == "", "挂在 win-A 的能力池绝不把推荐写进 win-A 的输入框"

    # window_id 对应的当前会话与 session_id 不符时拒绝显示
    assert begin_on_a(window_id="win-B", session_id="sess-A") is None


def test_suggestion_tab_hint_pill_reappears_after_accept_and_wraps_into_view(flow, suggestions, qtbot):
    """像素级实拍：按过一次 Tab 采纳后新推荐仍画『按 Tab 采纳』胶囊；超长推荐胶囊换行且不被框底裁切。"""
    from PyQt5.QtGui import QImage, QPainter
    from PyQt5.QtWidgets import QApplication

    area, _, _, _, reply = suggestions

    def render_with_hint(enabled: bool):
        area._suggestion_hint = enabled
        area.repaint()
        QApplication.processEvents()
        img = QImage(area.viewport().size(), QImage.Format_ARGB32)
        img.fill(0)
        painter = QPainter(img)
        area.viewport().render(painter)
        painter.end()
        return img

    area.setFixedWidth(430)
    area.show()

    # 1) 第一次推荐：正常画胶囊，并按 Tab 采纳
    reply("先检查缓存池的释放逻辑")
    qtbot.waitUntil(lambda: bool(area._suggestion_text), timeout=3000)
    qtbot.keyClick(area, Qt.Key_Tab)
    qtbot.keyRelease(area, Qt.Key_Tab)
    assert area.toPlainText() != ""

    # 2) 再收到长推荐（超宽必折行）：开/关 hint 渲染差分像素必须大于 0 且在 viewport 范围内
    long_reply = (
        "考虑到目前数据库连接池在高并发写入下依然会出现锁竞争问题，建议先把空闲连接的保活心跳间隔缩短到十秒，"
        "同时针对慢查询接口补一组完整的延迟基线压测，拿到对比数据后再决定兜底策略。"
    )
    area.clear()
    reply(long_reply)
    qtbot.waitUntil(lambda: area._suggestion_text == long_reply, timeout=3000)
    box = area._suggestion_hint_box()
    assert box is not None
    _h, _f, r = box
    QApplication.processEvents()
    img_on = render_with_hint(True)
    img_off = render_with_hint(False)
    area._suggestion_hint = True

    cols = []
    rows = []
    for y in range(img_on.height()):
        for x in range(img_on.width()):
            if img_on.pixel(x, y) != img_off.pixel(x, y):
                cols.append(x)
                rows.append(y)
    assert len(cols) > 30, f"渲染开/关推荐胶囊像素差只有 {len(cols)} 个，胶囊没有真正画出来"
    assert min(cols) >= int(r.x()) - 3 and max(cols) <= int(r.right()) + 3
    assert min(rows) >= int(r.y()) - 3 and max(rows) <= int(r.bottom()) + 3
    assert r.top() >= 0 and r.bottom() <= area.viewport().height(),         f"胶囊超出输入框底边: pill.bottom={r.bottom()}, viewport.height={area.viewport().height()}"


def test_rebinding_same_session_restores_ghost(flow, suggestions, qtbot):
    mw = flow["mw"]
    area, calls, _, _, reply = suggestions
    reply("把内存也列出来")
    qtbot.waitUntil(lambda: area._suggestion_text == "把内存也列出来")
    mw._display_current_session()
    qtbot.waitUntil(lambda: area._suggestion_text == "把内存也列出来", timeout=1400)
    assert len(calls) == 1


def test_reopen_after_temporary_input_block(flow, suggestions, qtbot):
    mw = flow["mw"]
    sid = mw._current_session_id
    area, calls, _, _, reply = suggestions
    reply("再试一次")
    qtbot.waitUntil(lambda: area._suggestion_text == "再试一次")
    _open_history(flow, "ui-predict-temp-block")
    mw._switch_to_session_by_id(sid)
    area.setReadOnly(True)
    qtbot.wait(180)
    assert not area._suggestion_text
    area.setReadOnly(False)
    qtbot.waitUntil(lambda: area._suggestion_text == "再试一次", timeout=1400)
    assert len(calls) == 1


def test_restore_after_plugin_reload(flow, suggestions, qtbot, ui_capture):
    area, calls, _, registry, reply = suggestions
    reply("把这组数据也对比一下")
    qtbot.waitUntil(lambda: area._suggestion_text == "把这组数据也对比一下")
    assert registry.unload_plugin("system-follow-up")
    assert not area._suggestion_text
    assert registry.load_plugin("system-follow-up", Path(__file__).resolve().parents[2] / "plugins/system-follow-up")
    qtbot.waitUntil(lambda: area._suggestion_text == "把这组数据也对比一下", timeout=1600)
    ui_capture(flow["mw"]._input_card, "reload-restored")
    assert len(calls) == 1


def test_transient_failure_retries_without_switch(suggestions, monkeypatch, qtbot):
    import httpx

    area, calls, _, _, reply = suggestions

    def flaky(client, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise httpx.ConnectError("SSL: UNEXPECTED_EOF_WHILE_READING")
        return '{"suggestion":"再测峰值"}'

    monkeypatch.setattr("plugins.foundation.utils.http_client.chat_completion_text", flaky)
    reply()
    qtbot.waitUntil(lambda: area._suggestion_text == "再测峰值", timeout=3000)
    assert len(calls) == 2


def test_draft_predates_reply_and_is_deleted_later(suggestions, qtbot):
    area, calls, _, _, reply = suggestions
    area.insertPlainText("回复还没结束时开始的草稿")
    reply("再看下峰值内存")
    qtbot.wait(130)
    assert not calls and not area._suggestion_candidate
    area.clear()
    qtbot.waitUntil(lambda: area._suggestion_text == "再看下峰值内存", timeout=1600)
    assert len(calls) == 1


def test_rejected_suggestion_stays_closed_after_reload(flow, suggestions, qtbot):
    area, calls, _, registry, reply = suggestions
    reply("再对比执行耗时")
    qtbot.waitUntil(lambda: bool(area._suggestion_text))
    qtbot.keyClick(area, Qt.Key_Escape)
    assert registry.unload_plugin("system-follow-up")
    assert registry.load_plugin("system-follow-up", Path(__file__).resolve().parents[2] / "plugins/system-follow-up")
    sid = flow["mw"]._current_session_id
    qtbot.waitUntil(lambda: sid in _follow_up_controller()._cache)
    assert _follow_up_controller()._cache[sid][1] == ""
    assert len(calls) == 1 and not area._suggestion_text


def test_late_chunk_cannot_hide_complete_result(flow, suggestions, qtbot):
    mw = flow["mw"]
    area, calls, release, _, reply = suggestions
    release.clear()
    reply("再看下峰值内存")
    qtbot.waitUntil(lambda: len(calls) == 1)
    _follow_up_controller()._on_stream_chunk(mw._current_session_id, "迟到的正文")
    release.set()
    qtbot.waitUntil(lambda: area._suggestion_text == "再看下峰值内存", timeout=1800)
    assert len(calls) == 1
