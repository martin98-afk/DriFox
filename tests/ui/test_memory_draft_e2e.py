"""桌面窗口的真实工具执行器完成记忆草稿闭环，不接外部模型。"""

from pathlib import Path

import pytest

pytestmark = pytest.mark.ui


def test_memory_draft_through_desktop_tool_executor(ui_app, qtbot, tmp_path):
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    from plugins.conversation_engine.services.clients import by_scope

    workspace = window.backend.tool_executor
    assert workspace is not None
    executor = by_scope(workspace.scope_id).backend.tool_executor
    assert executor is not None
    session_id = window._current_session_id
    assert session_id
    executor.set_workdir(str(tmp_path))

    def call(tool, **args):
        return executor.execute(tool, args, hook_context={"session_id": session_id})

    original = call("memory_read", scope="global")
    assert original.success, original.error
    broken = call("memory_write", scope="global", dry_run=True, content="## 错误分区\n- 桌面集成验收条目")
    assert not broken.success and "第 1 行" in broken.error, broken.to_dict()
    draft_id = broken.data["id"]
    path = Path(broken.data["path"])
    assert path.is_relative_to(tmp_path)
    assert path.is_file()
    assert call("memory_read", scope="global").content == original.content
    edited = call(
        "edit", path=str(path), oldString="## 错误分区", newString="## 工具与环境", description="修正草稿分区"
    )
    assert edited.success, edited.error
    checked = call("memory_write", id=draft_id, dry_run=True)
    assert checked.success and checked.data == broken.data, checked.to_dict()
    committed = call("memory_write", id=draft_id)
    assert committed.success, committed.error
    assert "桌面集成验收条目" in call("memory_read", scope="global").content
    assert not path.exists()
