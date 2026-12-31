"""交接走真实 tool_execute 中转。只替换模型传输及发往桌面的会话动作。"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from plugins.session_backend.core.conversation.chat_session import ChatSession
from plugins.tool_backend.loaders.plugin_tool_loader import _run_register
from plugins.tool_backend.toolkit.registry import ToolRegistry
from tests.plugins.test_handoff_plugin_tool import _VALID
from tests.plugins.test_local_ptc import worker as worker


@pytest.mark.parametrize("scenario", ["long", "corrected", "repeated"])
def test_handoff_worker_stops_after_transfer_or_failed_revision(worker, tmp_path, monkeypatch, scenario):
    registry = ToolRegistry.get_instance()
    root = Path(__file__).resolve().parents[2] / "plugins"
    for plugin, module in (("system-handoff", "update_handoff"), ("assistant_hub", "tool_search_tools")):
        assert _run_register(registry, plugin, root / plugin / "tools" / f"{module}.py", root, {})
    sent, requests, errors, saved, finished = [], [], [], [], []
    caps = {"session.read": lambda: {}, "session.handoff": lambda **kw: sent.append(kw) is None}
    monkeypatch.setitem(registry.get("update_handoff").impl.__globals__, "_cap", lambda ctx, name: caps[name])
    session = ChatSession()
    session.add_user_message("请交接到新会话继续")
    worker.session_id = session.session_id
    worker.session_messages = session.messages
    worker.messages = list(session.messages)
    worker.tools = [registry.get("tool_execute").schema]
    worker.llm_config = {"模型名称": "local-test", "context_limit": 128000}
    worker.tool_resources.set_workdir(str(tmp_path))
    from tests.runtime_probe import drive, model_probe

    worker = model_probe(
        worker.messages, session.messages, worker.llm_config, tools=worker.tools, session_id=worker.session_id,
        tool_resources=worker.tool_resources, permission_check_callback=lambda *_: "allow",
    )
    full = _VALID.replace("版本 1", "已完成核对。\\n" * 800)

    def model(messages, **kwargs):
        requests.append(len(messages))
        assert len(requests) <= 2, "同一轮不得反复生成交接文档"
        valid = scenario == "long" or (scenario == "corrected" and len(requests) == 2)
        body = full if valid else "## 任务目标\\n" + "变更" * (1000 + len(requests))
        args = {"tool_name": "update_handoff", "arguments": {"content": body, "switch": True}}
        call_id = f"transfer-{len(requests)}"
        worker._current_tool_calls[call_id] = {
            "id": call_id,
            "type": "function",
            "function": {"name": "tool_execute", "arguments": json.dumps(args, ensure_ascii=False)},
        }
        return True, False

    monkeypatch.setattr(worker, "_make_api_call", model)
    monkeypatch.setattr(worker, "_serialize_for_api", lambda msgs: SimpleNamespace(messages=list(msgs)))
    worker._owner.finished_with_messages.connect(lambda msgs: saved.append(list(msgs)), mode="direct")
    worker._owner.finished_with_content.connect(finished.append, mode="direct")
    worker._owner.error_occurred.connect(errors.append, mode="direct")
    drive(worker)
    assert len(requests) == (1 if scenario == "long" else 2), errors
    results = [m for m in saved[-1] if m.get("role") == "tool"]
    assert [r["name"] for r in results] == ["update_handoff"] * len(requests)
    if scenario == "repeated":
        assert not sent and not finished and not (tmp_path / ".drifox/handoff").exists()
        assert len(errors) == 1 and "tool_retry_exhausted" in errors[0]
        assert all(not m["success"] and "缺失" in m["content"] for m in results)
    else:
        assert not errors and len(finished) == len(sent) == 1
        assert sent[0]["content"] == full and results[-1]["success"]
