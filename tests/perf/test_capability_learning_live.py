"""显式开启才请求真实模型。仅发送合成任务和三项白名单工具，绝不执行模型给出的命令。"""

import json
import os
from collections import Counter
from pathlib import Path

import pytest

from plugins.tool_runtime.runtime import capability_learning as learning
from plugins.tool_runtime.runtime import capability_methods as methods
from drifox_zero import sdk
from tests.core.test_capability_automatic import direct as direct
from tests.core.test_capability_learning import lab as lab
from tools.eol_guard import write_text_keep_eol

pytestmark = [
    pytest.mark.perf,
    pytest.mark.skipif(os.getenv("DRIFOX_LEARNING_LIVE") != "1", reason="需显式开启付费模型评测"),
]
_MODEL = "MiniMax-M3.1-Flash"
_CASES = (("部署记录", "version"), ("构建产物", "size"), ("服务监控", "status"), ("销售订单", "total"))
_ARMS = ("cold", "lookup", "notice", "full")
_NAMES = ("snapshot_a", "snapshot_b")


def _tool(direct, name):
    fn = direct.reg.get(name).schema["function"]
    return dict(name=name, description=fn["description"], input_schema=fn["parameters"])


def _trial(client, direct, task, expected, target):
    direct.start(task)
    hint = "\n".join(note["content"] for note in direct.notes)
    tools = [_tool(direct, name) for name in ("tool_search", *_NAMES)]
    system = "snapshot_a 和 snapshot_b 是本项目仅有的两个数据接口，返回不同字段，均已绑定当前查询对象。请查询实时值，只有一次业务读取额度（并行调用也只处理第一个），检索不计费。最终只回复字段原值。"
    messages = [{"role": "user", "content": task}]
    usage = Counter()
    calls, searches, chars, reply = [], [], len(hint), ""
    details_before_call = False
    extra = 0
    for attempt in range(6):
        result = client.post(
            "messages",
            json=dict(
                model=_MODEL,
                max_tokens=600,
                system=system + hint,
                messages=messages,
                tools=tools,
            ),
        )
        result.raise_for_status()
        data = result.json()
        assert data["model"] == _MODEL
        usage.update({k: v for k, v in data["usage"].items() if isinstance(v, int)})
        blocks = data["content"]
        requests = [block for block in blocks if block["type"] == "tool_use"]
        if not requests:
            reply = "".join(b["text"] for b in blocks if b["type"] == "text").strip()
            break
        messages.append(dict(role="assistant", content=blocks))
        results = []
        for request in requests[:4]:
            name, args = request["name"], request["input"]
            content = "不可用，请用现有接口。"
            if name in _NAMES and calls:
                extra += 1
                content = "业务额度已用完。"
            elif name in _NAMES:
                calls.append(name)
                content = direct.call(name).content
            elif name == "tool_search" and len(searches) < 5:
                if args.get("mode") == "experience" or args.get("experience_id"):
                    output = direct.call(
                        "tool_search",
                        **{k: v for k, v in args.items() if k in ("mode", "queries", "experience_id", "top_k", "page")},
                    )
                    content = output.content or output.error
                    if args.get("experience_id") and not calls and target in content:
                        details_before_call = True
                    searches.append("detail" if args.get("experience_id") else "list")
                else:
                    content = "本任务的两个业务接口都已列出。"
                    searches.append("other")
                chars += len(content)
            results.append(dict(type="tool_result", tool_use_id=request["id"], content=content))
        if len(results) != len(requests):
            break
        messages.append(dict(role="user", content=results))
    return dict(
        first=calls[:1] == [target],
        solved=target in calls and reply == str(expected),
        calls=calls,
        extra=extra,
        detail_before=details_before_call,
        searches=searches,
        hint=len(hint),
        context=chars,
        usage=dict(usage),
        requests=attempt + 1,
    )


@pytest.mark.timeout(600)
def test_live_learning(direct, monkeypatch, tmp_path):
    import httpx

    base = os.environ["ANTHROPIC_BASE_URL"].rstrip("/") + "/v1/"
    assert base.startswith("https://")
    pointer = os.environ.get("DRIFOX_LEARNING_POINTER") == "1"
    output = Path(os.environ.get("DRIFOX_LEARNING_BENCH_DIR", tmp_path)) / (
        "live-pointer.json" if pointer else "live-single.json"
    )
    output.parent.mkdir(exist_ok=True, parents=True)
    values = {}

    def reader(name):
        return lambda: sdk.ToolResult(True, content=json.dumps(values[name]))

    for name in _NAMES:
        direct.add(name, "查询部署记录、构建产物、服务监控或销售订单的实时快照，返回 JSON。", reader(name))
    rows = []
    headers = {"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"}
    with httpx.Client(base_url=base, headers=headers, timeout=45, follow_redirects=False) as client:
        for index, (entity, field) in enumerate(_CASES):
            for side in range(2):
                correct, other = _NAMES[side], _NAMES[1 - side]
                task = f"查询{entity}并返回 JSON 字段 {field} 的原值"
                db = tmp_path / f"{index}-{side}.sqlite3"
                monkeypatch.setattr(learning, "_db_path", lambda db=db: db)
                direct.path = db
                values[correct], values[other] = {field: 12345}, {"count": 300}
                direct.start(task)
                direct.invoke(other)
                direct.invoke(correct)
                assert direct.deliver("12345")["method"]["proof"] == "target"
                expected = 47820 + index * 157
                values[correct] = {field: expected}
                offset = (index * 2 + side) % len(_ARMS)
                for arm in ("pointer",) if pointer else _ARMS[offset:] + _ARMS[:offset]:
                    with monkeypatch.context() as mp:
                        if arm == "cold":
                            mp.setattr(learning, "_db_path", lambda: tmp_path / "empty.sqlite3")
                        if arm == "lookup":
                            mp.setattr(learning, "_prior_advice", lambda *_: "")
                        if arm == "pointer":
                            advise = methods.advise
                            mp.setattr(methods, "advise", lambda *args: advise(*args, compact=True))
                        if arm == "notice":
                            mp.setattr(
                                learning,
                                "_prior_advice",
                                lambda *_: (
                                    "本项目有相似任务的操作记录。可先用 tool_search(mode=experience, queries=[本次任务]) 查询，再用 experience_id 查看步骤及核验范围。"
                                ),
                            )
                        mp.setattr(learning, "_store", lambda *_: None)
                        row = _trial(client, direct, "请帮我" + task, expected, correct)
                        rows.append(dict(case=index, side=side, arm=arm, **row))
                        print(index, side, arm, row["first"], row["solved"], row["searches"], flush=True)
                        write_text_keep_eol(output, json.dumps(dict(model=_MODEL, rows=rows), indent=2) + "\n")
    assert len(rows) == len(_CASES) * 2 * (1 if pointer else len(_ARMS))
