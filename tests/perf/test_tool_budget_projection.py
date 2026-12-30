"""对同一份系统工具快照交替测量，包含模型调用方需要的深拷贝。"""

import json
from statistics import median
from time import perf_counter_ns

import pytest

from plugins.assistant_hub.tools import schema_filter
from plugins.tool_runtime.toolkit.tool_loading import fit_tool_budget, project_tools
from tests.core.tool_discovery_fixtures import lab as lab
from tests.core.test_coding_discovery import coding as coding
from tests.core.test_tools_schema_snapshot import _engine, _FakeAgentMgr


@pytest.mark.perf
def test_frozen_budget_projection(coding, monkeypatch):
    team_only = coding.reg.team_only_tools()
    available = [s for s in coding.schemas if s["function"]["name"] not in team_only]
    schemas = schema_filter.filter_tools_schema(available, {"ai_capability_management": False})
    tools = project_tools(schemas, coding.cfg)
    full = project_tools(available, coding.cfg)

    def chars(items):
        return len(json.dumps(items, ensure_ascii=False, separators=(",", ":")))

    assert [s["function"]["name"] for s in tools] == [s["function"]["name"] for s in full]
    assert tools == full  # 查询协议不再随接管开关增删参数。
    assert chars(tools) < chars(available)
    print(f"tools={len(tools)} full_chars={chars(available)} projected_chars={chars(tools)}")
    engine = _engine(_FakeAgentMgr(tools))
    snap = dict(tools=tools, pins=set(), hash="frozen")
    monkeypatch.setattr(engine, "_get_tools_snapshot", lambda sid: snap)
    for window in (4096, 8192, 128000):
        cfg = dict(context_limit=window, model="gpt-4")
        expected = fit_tool_budget(tools, cfg, set())
        assert {"read", "tool_search", "tool_execute"} <= {s["function"]["name"] for s in expected}
        samples = [[], []]
        for i in range(13):
            for reuse in (i % 2, 1 - i % 2):
                start = perf_counter_ns()
                for _ in range(25):
                    if not reuse:
                        snap.pop("_budget_cache", None)
                    result = engine.get_session_tools_schema("same", cfg)
                samples[reuse].append((perf_counter_ns() - start) / 25000)
                assert result == expected and result is not expected
        cold, warm = (median(group[2:]) for group in samples)
        print(f"window={window} direct={len(expected)} recompute_us={cold:.2f} reuse_us={warm:.2f}")


@pytest.mark.perf
def test_one_search_delivers_three_complete_definitions(coding, tmp_path):
    import re

    from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker
    from plugins.tool_runtime.execution.tool_executor import ToolExecutor
    from tests.core.test_coding_discovery import _dispatch

    (tmp_path / "source.txt").write_bytes(b"queue=42\n")
    wanted = {"glob": {"pattern": "*.txt"}, "grep": {"pattern": "queue"}, "read": {"path": "source.txt"}}
    reply = coding.call("tool_search", queries=list(wanted), top_k=3)
    assert reply.success
    blocks = re.findall(
        r"^## (\w+)\n.*?^Parameters:\n\x60\x60\x60json\n([^\n]+)\n\x60\x60\x60", reply.content, re.M | re.S
    )
    assert [name for name, _ in blocks] == list(wanted)
    approved = []
    worker = OpenAIChatWorker(
        [],
        [],
        {},
        tools=[coding.reg.get(name).schema for name in ("tool_search", "tool_execute")],
        session_id="session-A",
        tool_executor=ToolExecutor(workdir=str(tmp_path)),
        permission_check_callback=lambda name, args: approved.append(name) or "allow",
    )
    for name, text in blocks:
        params = json.loads(text)
        assert params == coding.reg.get(name).schema["function"]["parameters"]
        assert set(params["required"]) <= wanted[name].keys()
        row = _dispatch(worker, name, wanted[name])
        assert row["success"] and ("source.txt" if name == "glob" else "queue=42") in row["content"]
    assert approved == [step for name in wanted for step in ("tool_execute", name)]
