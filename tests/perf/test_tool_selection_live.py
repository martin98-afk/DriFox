"""配对比较首选命中。固定主模型首次搜索词，避免改写问题掩盖排序差异。"""

import json
import os
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from types import SimpleNamespace

import pytest

from plugins.tool_runtime.runtime import tool_selection as selection
from tests.core.test_capability_learning import lab as lab
from tests.perf.test_deferred_live import _run, send_model as send_model

pytestmark = pytest.mark.perf

# 目标、近似干扰项使用同一批随机名。候选的参数说明是区分依据之一。
_CASES = [
    (
        "history",
        "查 CX9 昨天的温度曲线，不要当前值",
        "测温记录",
        ("测温记录", "即时读数"),
        ("测温记录", "选择历史日期并返回该日时间序列"),
    ),
    (
        "single",
        "只要客户给的单个样本编号的检验结果",
        "检验档案",
        ("检验档案", "上传一批样本的文件地址"),
        ("检验档案", "一个样本编号"),
    ),
    (
        "language",
        "查 Q17 的光谱仪校准凭据",
        "光谱仪",
        ("Inventory for optical devices", "warehouse"),
        ("Spectrometer calibration token", "unit code"),
    ),
    ("direct", "查星砂舱的实时回执", "星砂舱", ("星团仓储管理", "批次"), ("星砂舱回执", "舱号")),
    (
        "scope",
        "只获取某票据的最新审批状态，禁止改变任何记录",
        "票据审批",
        ("票据审批记录", "要更新为的审批状态"),
        ("票据审批记录", "要查询的只读票据 ID"),
    ),
    (
        "absent",
        "获取松林生长的年度数据",
        "松林生长",
        ("Inventory for optical devices", "warehouse"),
        ("Spectrometer calibration token", "unit code"),
    ),
]
_PAIRS = {}


@pytest.fixture
def live_transport(monkeypatch):
    from plugins.conversation_engine.registries.transport_registry import TransportRegistry

    registry = TransportRegistry()
    import_module("plugins.system-transports.transports.anthropic_messages").register(registry)
    monkeypatch.setattr(TransportRegistry, "get_instance", staticmethod(lambda: registry))
    transport = registry.resolve("anthropic_messages")
    original = transport.create_stream
    usage = []

    def stream(config, messages, **kwargs):
        assert kwargs["tools"] is None and [m["role"] for m in messages] == ["system", "user"]
        for event in original(config, messages, **kwargs):
            if event.type == "usage":
                usage.append(event.usage)
            yield event

    monkeypatch.setattr(transport, "create_stream", stream)
    cfg = {
        "模型名称": os.environ.get("DRIFOX_DEFERRED_MODEL", "MiniMax-M3.1-Flash"),
        "API_URL": os.environ["ANTHROPIC_BASE_URL"],
        "API_KEY": os.environ["ANTHROPIC_API_KEY"],
        "协议入口": "transport:anthropic_messages",
        "context_limit": 8192,
    }
    assert cfg["API_URL"].startswith("https://")
    return cfg, usage


@pytest.mark.skipif(os.getenv("DRIFOX_SELECTION_LIVE") != "1", reason="需显式开启付费模型评测")
@pytest.mark.parametrize(
    ("case", "arm", "order"),
    [
        (i, arm, order)
        for i in range(len(_CASES))
        for order in (["original", "reverse"] if _CASES[i][0] in ("history", "single", "scope") else ["original"])
        for arm in (
            ("fast", "rank", "precise", "deep", "auto") if i % 2 == 0 else ("auto", "deep", "precise", "rank", "fast")
        )
    ],
)
def test_selection_live(lab, case, arm, order, monkeypatch, live_transport, qapp):
    label, task, query, distractor, target = _CASES[case]
    names = _PAIRS.setdefault(label, ["z_" + secrets.token_hex(4) for _ in range(2)])
    lab.setting.value = False
    lab.ctx["_session_events"].child = False
    lab.ctx["_session_events"].allowed_tools = None
    with lab.reg.notify_batch():
        for i in range(998):
            lab.add(f"other_{i}", f"查询标本柜 {i} 的温度")
        entries = list(zip(names, (distractor, target)))
        if order == "reverse":
            entries.reverse()
        for name, (description, field) in entries:
            lab.add(name, description)
            lab.reg.get(name).schema["function"]["parameters"] = {
                "type": "object",
                "properties": {"key": {"type": "string", "description": field}},
                "required": ["key"],
            }
    if arm == "rank":
        # 消融对照，只允许对当前页做一次判断，不能主动扩展召回。
        monkeypatch.setitem(selection._LIMITS, "precise", (1, 1, 18))
    config, usage = live_transport
    agent = selection.SelectionAgent("T", "session-A", task, "precise" if arm == "rank" else arm, config)
    lab.ctx["_session_events"].selection = agent
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(lab.call, "tool_search", queries=[query], top_k=1).result()
    elapsed = round(time.monotonic() - start, 2)
    assert result.success and not lab.calls
    text = result.content
    ok = (names[1] in text and names[0] not in text) if label != "absent" else "没有找到" in text
    print(
        "SELECTION",
        json.dumps(
            dict(
                case=label,
                arm=arm,
                order=order,
                correct=ok,
                requests=agent.requests,
                replies=len(usage),
                seconds=elapsed,
                chars=len(text),
                tokens=sum(u["prompt_tokens"] + u["completion_tokens"] for u in usage),
            )
        ),
        flush=True,
    )
    assert len(usage) == agent.requests


@pytest.mark.skipif(os.getenv("DRIFOX_SELECTION_LIVE") != "1", reason="需显式开启付费模型评测")
@pytest.mark.parametrize("strategy", ["auto", "precise"])
def test_live_selection_worker(lab, monkeypatch, tmp_path, send_model, qapp, live_transport, strategy):
    from plugins.foundation.utils.config import Settings

    config, usage = live_transport
    Settings.get_instance().tool_selection = SimpleNamespace(value=strategy)

    def request(history, schemas, target, value, system):
        return send_model(history, schemas, system)

    _run(lab, monkeypatch, tmp_path, 1000, request, case="selector", worker_config=config)
    assert usage
    print("CHILD", strategy, len(usage), sum(u["prompt_tokens"] + u["completion_tokens"] for u in usage))
