"""请求工具快照的指纹、传递与延迟工作线程。"""

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from plugins.conversation_engine.core.engines.ui import engine


@pytest.mark.parametrize("size", [0, 1, 32, 33, 64, 65, 512])
def test_hash_matches_complete_json(size):
    tools = [{"é": i, "说明": "😀 字符串中也能有 ] 和 [", "z": [True, None, {"n": 1.1}]} for i in range(size)]
    blob = json.dumps(tools, ensure_ascii=False, sort_keys=True)
    assert engine._tools_schema_hash(tools) == hashlib.md5(blob.encode()).hexdigest()[:8]


def test_hash_falls_back_for_the_whole_list():
    tools: list[dict[str, object]] = [{"id": i} for i in range(90)]
    tools[67]["value"] = {1, 2, 3}
    assert engine._tools_schema_hash(tools) == hashlib.md5(repr(tools).encode()).hexdigest()[:8]


@pytest.mark.parametrize("previous_service", [False, True])
def test_snapshot_copy_keeps_aliases_and_custom_types(previous_service, monkeypatch):
    if previous_service:
        monkeypatch.setattr(engine, "_schemas_service", SimpleNamespace())

    class Item(dict):
        pass

    properties = Item(names=["edit", "read"])
    tools = [{"parameters": properties}, {"parameters": properties}]
    properties["parent"] = tools
    copied = engine._copy_tools(tools)
    copied[0]["parameters"]["names"].append("write")
    assert copied is not tools and copied[0]["parameters"] is copied[1]["parameters"]
    assert type(copied[0]["parameters"]) is Item
    assert copied[0]["parameters"]["parent"] is copied
    assert properties["names"] == ["edit", "read"]


def test_worker_deferred_until_first_request():
    # 子进程隔离 pytest 其他文件在收集时已导入的模块。
    code = """
import sys
from pathlib import Path
from tests._desktop_isolation import isolate_desktop
isolate_desktop()
from drifox_zero import configure
configure(Path.cwd())
from plugins.conversation_engine.core.conversation import executor
from plugins.conversation_engine.core.engines.ui.engine import _PreSendWorker
name = "plugins.conversation_engine.core.workers.chat_worker"
executor.ConversationExecutor(None, None, None, None)
assert name not in sys.modules
worker = _PreSendWorker(
    hook_mgr=None, session=None, user_text="", content_to_store=None,
    user_prompt_ctx=None, pre_user_ctx=None, post_user_ctx=None, llm_config={},
    adapter=None, current_agent=None, window_workdir="", agent_manager=None, tool_executor=None,
)
worker._do_hooks_and_build = worker.requestInterruption
worker.start()
assert worker.wait(10000) and not worker._error and name not in sys.modules
worker._do_hooks_and_build = lambda: None
worker.start()
assert worker.wait(10000) and not worker._error and name in sys.modules
assert executor.OpenAIChatWorker is sys.modules[name].OpenAIChatWorker
"""
    subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[2], timeout=30, check=True)
