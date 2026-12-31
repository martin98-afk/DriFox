"""运行中切回会话，正文和更改栏须使用同一轮工具记录。"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.ui.test_unified_session_flow import _seed_session, flow  # noqa: F401

pytestmark = pytest.mark.ui


def test_switch_back_restores_all_file_changes_before_next_result(flow, tmp_path):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.storage_backend.store.session_store import SessionStore

    mw, backend, qtbot = flow["mw"], flow["backend"], flow["qtbot"]
    registry = UIPluginRegistry.get_instance()
    loaded = registry.get_card_inline_panel("file-changes") is not None
    if not loaded:
        assert registry.load_plugin(
            "system-file-changes", Path(__file__).resolve().parents[2] / "plugins/system-file-changes"
        )
    try:
        session = mw.session_manager.get_current_session()
        sid = session.session_id
        flow["history_sids"].add(sid)

        def edit(call, name):
            target = tmp_path / name
            backup = tmp_path / f"{call}.bak"
            backup.write_bytes(b"old\n")
            backup.with_suffix(".after.bak").write_bytes(b"new\n")
            assert SessionStore.get_instance().record_file_operation(sid, call, "edit", str(target), str(backup))
            return [
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"id": call, "type": "function", "function": {"name": "edit", "arguments": "{}"}}],
                },
                {
                    "role": "tool",
                    "tool_call_id": call,
                    "name": "edit",
                    "arguments": {"path": name},
                    "content": "完成",
                    "success": True,
                },
            ]

        session.messages = [
            {"role": "user", "content": "上一轮"},
            *edit("old", "outside.py"),
            {"role": "assistant", "content": "已完成"},
        ]
        mw.history_manager.save_session(messages=session.messages, title="会话A", session_id=sid, project="UI测试项目")
        mw.history_manager.flush()
        mw._display_current_session()
        backend.bind_ui_session(sid, session)
        assert backend.send_message_to_engine("继续编辑")
        session.messages.append({"role": "user", "content": "继续编辑"})
        engine = flow["engines"][sid]
        other = "ui-flow-changes-b"
        _seed_session(mw, other, "会话B", [{"role": "user", "content": "另一会话"}])
        flow["seeded"].add(other)
        mw._switch_to_session_by_id(other)
        qtbot.waitUntil(lambda: backend._ui_session_id == other)

        # 后台工具轮次已完成，窗口侧的 messages_updated 还未到达。
        messages = [*session.messages, *edit("first", "page.py"), *edit("second", "test_references.py")]
        worker = SimpleNamespace(_current_session_messages=messages, _response_content_blocks=[])
        engine.get_current_worker = lambda: worker
        mw._switch_to_session_by_id(sid)
        qtbot.waitUntil(lambda: backend._ui_session_id == sid and mw._current_assistant_card is not None)

        def files():
            panel = mw._current_assistant_card.get_inline_panel("file-changes")
            return [Path(row["path"]).name for row in panel.rows] if panel else []

        qtbot.waitUntil(lambda: files() == ["page.py", "test_references.py"], timeout=2500)
        assert not mw._current_assistant_card.get_inline_panel("file-changes").parentWidget().collapsed
        messages.extend(edit("third", "view.test.cjs"))
        engine.emit("tool_result_received", "third", "edit", {"path": "view.test.cjs"}, messages[-1])
        expected = ["page.py", "test_references.py", "view.test.cjs"]
        qtbot.waitUntil(lambda: files() == expected)

        # 再次切走后仅补发后台快照中的增量，不能依赖下一个实时事件。
        mw._switch_to_session_by_id(other)
        qtbot.waitUntil(lambda: backend._ui_session_id == other)
        messages.extend(edit("fourth", "next.py"))
        mw._switch_to_session_by_id(sid)
        qtbot.waitUntil(lambda: backend._ui_session_id == sid and mw._current_assistant_card is not None)
        qtbot.waitUntil(lambda: files() == [*expected, "next.py"])
    finally:
        if not loaded:
            registry.unload_plugin("system-file-changes")
