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
    from plugins.conversation_engine.services.clients import by_scope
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
    session.messages = [{"role": "user", "content": "算法"}, {"role": "assistant", "content": "请继续"}]
    mw.history_manager.save_session(messages=session.messages, title="模型推荐", session_id=sid, project="UI测试项目")
    mw.history_manager.flush()
    mw._display_current_session()
    backend.bind_ui_session(sid, session)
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
        session.messages.extend(
            [{"role": "user", "content": "对比这两种方案"}, {"role": "assistant", "content": answer}]
        )
        engine.emit("content_received", answer)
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

    from plugins.conversation_engine.contracts.request_control import current_request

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
