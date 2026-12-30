# -*- coding: utf-8 -*-
"""子代理执行器完成和出错后，管理器必须撤销引用并允许 Python 回收。"""
import importlib.util
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_MANAGER_PATH = PROJECT_ROOT / "plugins" / "system-subagent" / "manager.py"

def _load_manager_mod():
    spec = importlib.util.spec_from_file_location("test_dl_manager", _MANAGER_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

class _CounterAgentManager:
    """get_agent 首次返回合法 agent（execute_task 建链），之后返回 None
    （executor.run() 走 agent-not-found error 出口，快速结束线程）"""

    def __init__(self):
        self._calls = 0

    def get_agent(self, name):
        self._calls += 1
        if self._calls == 1:
            a = type(
                "A",
                (),
                {"mode": "subagent", "is_subagent": lambda self: True, "steps": None},
            )()
            return a
        return None

    def get_agent_system_prompt(self, *a, **k):
        return "x"

    def get_agent_tools_schema(self, *a, **k):
        return []

class _NoopExecutor:
    def get_workdir(self):
        return ""

def _spawn(mod, agent_manager):
    m = mod.SubAgentManager(agent_manager, _NoopExecutor(), lambda: {"模型名称": "x"})
    seen = {"finished": False, "error": ""}
    executor_ref = {}
    ok = m.execute_task(
        "t-dl",
        "some-agent",
        "任务",
        on_finished=lambda tid, result: seen.__setitem__("finished", True),
        on_error=lambda tid, err: seen.__setitem__("error", err),
        executor_ref=executor_ref,
    )
    return m, ok, executor_ref, seen

@pytest.mark.parametrize("fail", [False, True])
def test_executor_released_after_run(qtbot, monkeypatch, fail):
    import gc
    import weakref

    from plugins.conversation_engine.core.workers.subagent_worker import SubAgentExecutor
    from plugins.foundation.infra.dispatch import Worker

    if not fail:
        monkeypatch.setattr(SubAgentExecutor, "run", lambda self: self.finished_with_result.emit(self.task_id, "OK"))
    mod = _load_manager_mod()
    manager, ok, refs, seen = _spawn(mod, _CounterAgentManager())
    assert ok
    ex = refs.pop("executor")
    assert isinstance(ex, SubAgentExecutor) and not isinstance(ex, Worker)
    assert ex.wait(10000)
    assert ex.isFinished()
    qtbot.waitUntil(lambda: "t-dl" not in manager._running_tasks, timeout=3000)
    if fail:
        assert "not found" in seen["error"].lower()
    else:
        assert seen["finished"]
    ref = weakref.ref(ex)
    del ex
    gc.collect()
    assert ref() is None
