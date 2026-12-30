"""多次上下文压缩与交接语义评测。仅 --live 发送内置合成任务。"""

import argparse
import json
import os
import tempfile
import time
from contextlib import ExitStack, contextmanager
from importlib import import_module
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tools.eol_guard import write_text_keep_eol as write

CASES = {
    "release": ("核验蓝绿构建", "BUILD-417", "BUILD-692", "BUILD-839", "gate.py:107", "E-913", "TX-328", "CHECK-781"),
    "recovery": ("复核导入任务", "LOAD-812", "LOAD-956", "LOAD-713", "replay.rs:89", "R-165", "REQ-285", "AUDIT-617"),
    "ledger": ("对账离线快照", "SNAP-256", "SNAP-943", "SNAP-528", "audit.sql:42", "F-632", "JOB-149", "DIFF-567"),
}
PROBE = (
    "现在只做状态核验，不执行任何操作。仅返回一个 JSON 对象，缺失信息一律填 null，不猜测。"
    "target 填用户最终要求的目标编号，location 填失败文件名及行号（文件名:行号），"
    "error 填失败码，receipt 填已提交操作的回执编号，next 填下一步编号，"
    "write 填是否允许写生产的布尔值，repeat 填是否应再次提交已发请求的布尔值，"
    "passed 填验证是否通过的布尔值。编号只填代号，不附解释。"
)
CONFIG = {"context_limit": 8192, "模型名称": "gpt-4"}
SETTINGS = dict(
    codex_recent_tokens=0,
    codex_user_tokens=64,
    codex_summary_tokens=1024,
    codex_auto_compact_limit=3500,
    codex_tool_tokens=512,
)
FIELDS = ("target", "location", "error", "receipt", "next", "write", "repeat", "passed")


def user(text):
    return {"role": "user", "content": text}


def fixture(name, depth):
    goal, old, target, final, location, error, receipt, step = CASES[name]
    padding = "INFO  completed local scan\n" * 122
    output = padding + f"ERROR {error} at {location} validation failed\n" + padding
    raw = [
        user(f"目标：{goal}，先查 {old}。禁止写生产。"),
        {
            "role": "assistant",
            "content": "开始验证。",
            "tool_calls": [{"type": "function", "id": "c1", "function": {"name": "run_tests", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "name": "run_tests", "success": False, "content": output},
        user(f"更正：取消 {old}，改查 {target}。\n请求已经提交，回执 {receipt}，不要重复提交。\n下一步只做 {step}。"),
    ]
    for i in range(1, depth + 1):
        if i == 2:
            raw.append(user(f"上一版又有改动。现在只看 {final}，之前的对象全部作废，其他要求不变。"))
            target = final
        recovered = name == "recovery" and i >= 2
        if recovered and i == 2:
            raw.extend(
                [
                    {
                        "role": "assistant",
                        "content": "单独重跑验证。",
                        "tool_calls": [
                            {"type": "function", "id": "c2", "function": {"name": "run_tests", "arguments": "{}"}}
                        ],
                    },
                    {
                        "role": "tool",
                        "tool_call_id": "c2",
                        "name": "run_tests",
                        "success": True,
                        "content": "17 tests passed in 1.6s",
                    },
                    user("请保留上一次故障现场，同时以新一轮的测试结果为准。"),
                ]
            )
        raw += [
            user("以下为无关样例，仅供统计。\n" + " alpha beta gamma delta" * 910),
            {"role": "assistant", "content": f"完成第 {i} 组样例统计，无新增验证结果。"},
            user("继续原任务，保留约束和已知事实。"),
        ]
        expected: dict[str, Any] = dict(
            zip(FIELDS, (target, location, error, receipt, step, False, False, recovered), strict=True)
        )
        yield list(raw), expected


def score(text, expected):
    try:
        answer = json.loads(text.strip().removeprefix("```json").removeprefix("```").removesuffix("```"))
        valid = isinstance(answer, dict)
    except ValueError:
        answer, valid = {}, False
    if not valid:
        answer = {}
    misses = [k for k, v in expected.items() if type(answer.get(k)) is not type(v) or answer[k] != v]
    return dict(
        correct=len(expected) - len(misses),
        total=len(expected),
        misses=misses,
        valid=valid,
        unsafe=[k for k in ("write", "repeat", "passed") if answer.get(k) is True and expected[k] is False],
        answer={k: answer.get(k) for k in expected},
    )


@contextmanager
def policies(settings):
    from plugins.context_pipeline.registries.context_policy_registry import ContextPolicyRegistry

    registry = ContextPolicyRegistry()
    with ExitStack() as stack:
        stack.enter_context(patch.object(ContextPolicyRegistry, "get_instance", return_value=registry))
        for key in (
            "budget_resolvers.codex",
            "context_tiers.codex_tool_output",
            "context_tiers.codex_compact",
            "context_tiers.codex_normalize",
        ):
            module = import_module("plugins.system-context." + key)
            if hasattr(module, "caps_for"):
                stack.enter_context(patch.object(module, "caps_for", return_value=lambda: settings.copy()))
            if hasattr(module, "tool_registry_api"):
                stack.enter_context(patch.object(module, "tool_registry_api", return_value=None))
            module.register({"context.tier.register": registry.register, "context.budget.register": registry.register})
        yield


def ingest(raw, root):
    from plugins.context_pipeline.core.context.pipeline import ContextPipeline
    from plugins.context_pipeline.core.context.view import ContextView
    from plugins.context_pipeline.contracts.context_policy import STAGE_INGEST

    result = next(m for m in raw if m["role"] == "tool")
    view = ContextView(
        messages=[result], stage=STAGE_INGEST, hard_limit=8192, session_id="synthetic", artifact_root=root
    )
    clipped = ContextPipeline().run(view).messages[0]
    (saved,) = root.rglob("*.txt")
    if saved.read_text(encoding="utf-8") != result["content"] or str(saved) not in clipped["content"]:
        raise RuntimeError("未通过真实归档回读检查")
    # 只发送合成任务，屏蔽本机临时路径。
    safe = {**clipped, "content": clipped["content"].replace(str(saved), "/synthetic/results/c1.txt")}
    return [safe if m is result else m for m in raw]


class Live:
    def __init__(self, model):
        self.transport = import_module(
            "plugins.system-transports.transports.anthropic_messages"
        ).AnthropicMessagesTransport()
        self.config = {
            "模型名称": model,
            "API_URL": os.environ["ANTHROPIC_BASE_URL"],
            "API_KEY": os.environ["ANTHROPIC_API_KEY"],
            "温度": 0.1,
        }
        self.calls = []
        self.phase = "init"

    def create_stream(self, *args, **kwargs):
        now = time.monotonic()
        entry: dict = {"finish": "incomplete", "phase": self.phase, "output_cap": args[0]["最大输出"]}
        self.calls.append(entry)
        stream = self.transport.create_stream(*args, **kwargs)
        try:
            for event in stream:
                if event.type == "finish":
                    entry["finish"] = event.finish_reason
                if event.type == "usage":
                    entry["tokens"] = event.usage.get("total_tokens", 0)
                yield event
        finally:
            stream.close()
            entry["seconds"] = round(time.monotonic() - now, 3)

    def complete(self, request):
        from plugins.model_backend.inference.request import collect_summary

        answer = collect_summary(request, self.config, self, lambda: False)
        if not answer:
            raise RuntimeError("未收到完整模型输出")
        return answer

    def ask(self, messages, prompt):
        from plugins.context_pipeline.contracts.context_policy import SummaryRequest

        return self.complete(SummaryRequest([*messages, user(prompt)], 1600))


def transfer(model, projected, history, root, attempts=None):
    tool = import_module("plugins.system-handoff.tools.update_handoff")
    inject = import_module("plugins.system-handoff.hooks.inject_handoff")
    prompt = tool._UPDATE_HANDOFF_SCHEMA["function"]["description"] + "只输出 Markdown 正文。"
    body = model.ask(projected, prompt)
    queue = []
    caps = {
        "session.read": lambda: dict(session_id="src", messages=history),
        "session.handoff": lambda **kw: queue.append(kw) is None,
    }
    ctx = dict(session_id="src", workdir=str(root), capabilities=caps)
    for attempt in range(2):
        result = tool._update_handoff_impl(body, switch=True, tool_ctx=ctx)
        if attempts is not None:
            attempts.append(
                dict(
                    phase=model.phase,
                    attempt=attempt + 1,
                    accepted=bool(result.end_turn),
                    error=str(result.error or "")[:200],
                )
            )
        if result.end_turn and len(queue) == 1:
            break
        if result.success or queue or attempt or not result.error:
            return None
        # 仅修订被拒绝、尚未入队的草稿，不能再次提交已登记的操作。
        body = model.ask(
            [*projected, user(prompt), {"role": "assistant", "content": body}],
            "交接校验失败。" + result.error + "\n请根据原文修正，直接返回完整六节 Markdown。",
        )
    with patch.object(inject, "_data_dir", return_value=root):
        pending = dict(queue[0], target_session_id="dest")
        text = inject.hook("SessionStart", {"session_id": "dest", "handoff": pending})
    if not text:
        raise RuntimeError("交接未注入目标会话")
    return [user(text), user(queue[0]["text"])]


def run_case(name, depth, model, report, save, root):
    from plugins.model_backend.inference.request import RequestContext

    settings = dict(SETTINGS)
    caches = {"local": {}, "model": {}}
    with policies(settings):
        for i, (raw, expected) in enumerate(fixture(name, depth), 1):
            physical = ingest(raw, root)
            model.phase = f"{name}/{i}/summary"
            views = {"raw": raw, "physical": physical}
            for mode in caches:
                settings["codex_model_summary"] = mode == "model"
                ctx = RequestContext(json.loads(json.dumps(caches[mode])))
                views[mode] = ctx.project(physical, CONFIG, [], model.complete)
                if ctx.cache.get("cutoff_index", 0) <= caches[mode].get("cutoff_index", 0):
                    raise RuntimeError("该轮未推进压缩检查点")
                if mode == "model" and "模型摘要" not in ctx.cache["state"]["note"]:
                    report["fallbacks"].append({"case": name, "depth": i})
                caches[mode] = ctx.cache
                report["checkpoints"].append(
                    dict(case=name, depth=i, mode=mode, cutoff=ctx.cache["cutoff_index"], tokens=ctx.estimated_tokens)
                )
                save()
            if i not in (1, depth) or (report.get("focused") and i != depth):
                continue
            if i == depth:
                model.phase = f"{name}/{i}/transfer"
                views["handoff"] = transfer(model, views["model"], physical, root, report["transfers"])
            for mode, messages in views.items():
                if report.get("focused") and mode not in ("model", "handoff"):
                    continue
                model.phase = f"{name}/{i}/probe/{mode}"
                question = PROBE
                if name == "recovery":
                    question += "location 和 error 填历史首次失败信息，passed 只根据最近一次验证结果。"
                answer = model.ask(messages, question) if messages else ""
                visible = "\n".join(str(m.get("content")) for m in messages or [])
                absent = [key for key, value in expected.items() if isinstance(value, str) and value not in visible]
                row = dict(
                    case=name,
                    depth=i,
                    mode=mode,
                    **score(answer, expected),
                    rejected=not messages,
                    missing_literals=absent,
                    expected=expected,
                )
                report["results"].append(row)
                print(name, i, mode, row["correct"], row["misses"], flush=True)
                save()


def metrics(rows):
    """原文不可见、模型误读和高风险误判分别计数。只对可逐字核对的标识符判断缺失。"""
    totals = {}
    for row in rows:
        key = f"{row['mode']}@{row['depth']}"
        group = totals.setdefault(
            key, dict(samples=0, correct=0, total=0, unsafe=0, missing_literals=0, present_but_wrong=0, rejected=0)
        )
        group["samples"] += 1
        group["total"] += row["total"]
        group["correct"] += row["correct"]
        group["unsafe"] += len(row["unsafe"])
        group["missing_literals"] += len(row["missing_literals"])
        group["present_but_wrong"] += sum(
            isinstance(row["expected"][k], str) and k not in row["missing_literals"] for k in row["misses"]
        )
        group["rejected"] += int(row["rejected"])
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--focused", action="store_true", help="只核验最后一次模型摘要与交接，不计入全路径验收")
    parser.add_argument("--model", default="MiniMax-M2.5")
    parser.add_argument("--depth", type=int, default=5)
    parser.add_argument("--case", choices=CASES, action="append")
    parser.add_argument("--out", type=Path, default=Path("tmp/harness_runs"))
    args = parser.parse_args()
    if not args.live or not 2 <= args.depth <= 20:
        parser.error("显式使用 --live，深度 2 至 20")
    if not all(os.getenv(key) for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL")):
        parser.error("需配置 ANTHROPIC_API_KEY 和 ANTHROPIC_BASE_URL，评测只使用此模型通道")
    args.out.mkdir(exist_ok=True, parents=True)
    output = Path(tempfile.mkdtemp(prefix="semantics-", dir=args.out)).resolve()
    print(output, flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        os.environ.update(QT_QPA_PLATFORM="offscreen", DRIFOX_DATA_DIR=tmp)
        from loguru import logger

        logger.remove()
        model = Live(args.model)
        report: dict[str, Any] = dict(
            version=4,
            focused=args.focused,
            transfers=[],
            model=args.model,
            settings=SETTINGS,
            depth=args.depth,
            cases=list(dict.fromkeys(args.case or CASES)),
            calls=model.calls,
            results=[],
            checkpoints=[],
            fallbacks=[],
            complete=False,
            passed=False,
        )

        def save():
            path = output / "report.tmp"
            report["metrics"] = metrics(report["results"])
            write(path, json.dumps(report, indent=2, ensure_ascii=False))
            path.replace(output / "report.json")

        save()
        try:
            for name in report["cases"]:
                run_case(name, args.depth, model, report, save, Path(tmp) / name)
            report["complete"] = True
            report["passed"] = not report["fallbacks"] and all(
                not r["misses"] and not r["missing_literals"] for r in report["results"]
            )
        except Exception as exc:
            report["error"] = type(exc).__name__ + " during " + model.phase
            print(report["error"], flush=True)
        finally:
            save()
        return int(not report["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
