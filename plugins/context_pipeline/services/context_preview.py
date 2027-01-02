"""Context budget settings and isolated sample projection for desktop clients."""

import json
from difflib import SequenceMatcher
from typing import Any

from ..dependencies import base_tokens, model_capabilities_api


def percent_value(group: dict, field: Any, values: dict, window: int) -> int:
    """字段当前值换算成百分比（预算触发页统一按百分比显示）。"""
    pipeline = field.pipeline
    value = _int(values.get(f"{group['plugin']}::{field.key}"), _int(field.default, 0))
    scale = str(pipeline.get("scale") or "tokens")
    if scale == "percent":
        return value
    if scale == "auto":
        unit = "auto"
        unit_field = pipeline.get("unit_field")
        if unit_field:
            unit = str(values.get(f"{group['plugin']}::{unit_field}", "auto") or "auto")
        if unit == "percent" or (unit == "auto" and 0 < value <= 100):
            return value
        if value <= 0:
            return 90
        return round(value * 100 / max(1, window))
    return round(value * 100 / max(1, window))


def _line_tokens(window: int, effective: int, value: int, pipeline: dict, group: dict, values: dict) -> int | None:
    scale = str(pipeline.get("scale") or "tokens")
    of = str(pipeline.get("of") or "window")
    if scale == "auto":
        unit = "auto"
        unit_field = pipeline.get("unit_field")
        if unit_field:
            unit = str(values.get(f"{group['plugin']}::{unit_field}", "auto") or "auto")
        if unit == "percent" or (unit == "auto" and 0 < value <= 100):
            return window * min(max(value, 0), 100) // 100
        if value <= 0:
            return window * 9 // 10
        return value
    if scale == "percent":
        base = effective if of == "effective" else window
        return base * min(max(value, 0), 100) // 100
    return value


def _sample_defaults():
    return {"模型名称": "gpt-4", "context_limit": 8192}


def thresholds(config, groups: list[dict[str, Any]], values: dict[str, Any]):
    if config is None:
        config = _sample_defaults()
    try:
        window = int(model_capabilities_api.resolve_context_limit(config) or 128000)
    except Exception:
        window = 128000
    effective = window
    for group in groups:
        for field in group["fields"]:
            pipeline = field.pipeline
            if pipeline.get("role") != "capacity":
                continue
            value = _int(values.get(f"{group['plugin']}::{field.key}"), _int(field.default, 100))
            if pipeline.get("scale") == "percent":
                effective = max(1, window * max(1, min(100, value)) // 100)
            else:
                effective = max(1, value)
    lines: list[dict[str, Any]] = []
    for group in groups:
        for field in group["fields"]:
            pipeline = field.pipeline
            if pipeline.get("role") != "line":
                continue
            value = _int(values.get(f"{group['plugin']}::{field.key}"), _int(field.default, 0))
            tokens = _line_tokens(window, effective, value, pipeline, group, values)
            if tokens is None:
                continue
            lines.append({
                "group": group["id"],
                "key": f"{group['plugin']}::{field.key}",
                "label": field.label,
                "style": str(pipeline.get("style") or "line"),
                "tokens": int(tokens),
                "value": int(value),
                "percent": round(min(100.0, tokens * 100.0 / max(1, effective)), 2),
            })
    return window, effective, lines


def draft_changes(key, value, field, previous):
    updates = {}
    if field is not None and field.type == "number":
        value = _int(value, _int(previous, 0))
        pipeline = field.pipeline or {}
        if pipeline.get("role") in ("line", "capacity"):
            # 预算触发页统一按百分比编辑：夹到 1~100，auto 单位字段同步改为 percent
            lo = max(1, field.min) if field.min is not None else 1
            hi = min(100, field.max) if field.max is not None else 100
            value = max(lo, min(hi, value))
            if pipeline.get("scale") == "auto":
                unit_field = pipeline.get("unit_field")
                if unit_field:
                    plugin, _, _ = key.partition("::")
                    updates[f"{plugin}::{unit_field}"] = "percent"
        else:
            if field.min is not None:
                value = max(field.min, value)
            if field.max is not None:
                value = min(field.max, value)
    elif field is not None and field.type == "select":
        allowed = {v for v, _label in field.options}
        if str(value) not in allowed:
            return {}
        value = str(value)
    updates[key] = value
    return updates


def _sample_context():
    system = (
        "你是软件工程助手。遵循当前项目的 API 兼容和测试约束，保留用户目标、关键决策、未解决问题及最近工具结果。"
    )
    payload = json.dumps(
        {
            "status": "ok",
            "files": [
                {
                    "path": f"src/module_{i:02}.py",
                    "summary": ("implementation detail with caller contract and regression notes " * 16),
                }
                for i in range(100)
            ],
            "tests": [
                {
                    "name": f"test_case_{i}",
                    "result": "passed",
                    "details": ("assertion trace and expected state transition " * 12),
                }
                for i in range(75)
            ],
            "logs": [
                ("worker completed; cache refreshed; no pending error; session checkpoint validated") * 12
                for _ in range(40)
            ],
        },
        ensure_ascii=False,
        indent=2,
    )
    log = "\n".join(f"test_{i:03}  \x1b[32mPASS\x1b[0m    " for i in range(70))
    calls = [
        {
            "id": "report",
            "type": "function",
            "function": {"name": "read_file", "arguments": '{"path":"report.json"}'},
        },
        {"id": "tests", "type": "function", "function": {"name": "run_tests", "arguments": "{}"}},
        {"id": "check", "type": "function", "function": {"name": "lint", "arguments": "{}"}},
    ]
    messages = [
        {"role": "user", "content": "检查工具链并修复回归问题，保持公开 API 与用户约束。"},
        {"role": "assistant", "content": "先定位实现入口和相关测试，再整理低风险改动。"},
        {"role": "assistant", "content": "", "tool_calls": calls},
        {"role": "tool", "name": "read_file", "tool_call_id": "report", "content": payload},
        {"role": "tool", "name": "run_tests", "tool_call_id": "tests", "content": log},
        {"role": "assistant", "content": "测试已通过，静态检查中断。"},
        {"role": "user", "content": "保留兼容性要求，并说明哪些检查没有通过。"},
        {"role": "assistant", "content": "将按现有架构修复，并验证上下文压缩后的请求投影。"},
    ]
    return system, messages


def _trial_input(stage, plan, config, choice, selected, comparison, sample):
    providers = {
        tier.id: tier for tier in plan.chain
        if getattr(tier, "preview_safe", False) is True and getattr(tier, "preview_sample", None) is not None
    }
    options = [{"value": "auto", "label": "跟随所选步骤"}, {"value": "system", "label": "系统样例"}]
    options.extend({"value": "tier:" + key, "label": tier.label} for key, tier in providers.items())
    if choice not in {option["value"] for option in options}:
        choice = "auto"
    if choice == "auto":
        key = comparison or selected
    else:
        key = choice.removeprefix("tier:")
    tier = providers.get(key) if choice != "system" else None
    note = ""
    if tier is not None:
        try:
            data: Any = tier.preview_sample
            if callable(data):
                data = data(stage)
            if isinstance(data, str):
                role = "tool" if stage == "ingest" else "user"
                data = {"messages": [{"role": role, "content": data}]}
            if not isinstance(data, dict):
                raise ValueError
            messages = data["messages"]
            system = data.get("system", "")
            if not isinstance(system, str) or not isinstance(messages, list) or not messages:
                raise ValueError
            if not all(isinstance(m, dict) and isinstance(m.get("role"), str) for m in messages):
                raise ValueError
            if any(not isinstance(call, dict) or not isinstance(call.get("function", {}), dict)
                   for message in messages for call in message.get("tool_calls") or ()):
                raise ValueError
            if stage == "ingest" and not any(m["role"] == "tool" for m in messages):
                raise ValueError
            note = f"插件样例 · {tier.label} · 按当前阶段完整顺序试跑。"
            if "context_limit" in data:
                size = int(data["context_limit"])
                if size <= 0:
                    raise ValueError
                note += f" 模拟窗口 {size:,} tokens。"
                config.update({"声明_上下文长度": size, "context_limit": size, "最大Token": size})
            return system, messages, options, choice, note
        except Exception:
            note = f"「{tier.label}」样例不可用，已使用系统样例。"
    system, messages = sample if sample is not None else _sample_context()
    return system, messages, options, choice, note


def project_sample(stage, plan, config, selected="", choice="auto", comparison="", sample=None, artifact_root=None):
    from .context_editor import preview

    config = config or _sample_defaults()
    # Synthetic previews never receive saved account fields, transport secrets or provider callbacks.
    allowed = {"模型名称", "provider_name", "context_limit", "最大Token", "上下文长度", "声明_上下文长度",
               "最大输出", "声明_最大输出", "max_new_tokens", "思考模式", "思考预算", "思考等级"}
    config = {k: v for k, v in config.items() if k in allowed and type(v) in (str, int, float, bool)}
    system, messages, options, choice, sample_note = _trial_input(
        stage, plan, config, choice, selected, comparison, sample
    )
    ingest = stage == "ingest"
    sample, safe_ids, view = preview(stage, plan, messages, config, system, artifact_root)

    stats = {stat.tier_id: stat for stat in view.stats}
    initial = previous = _message_cards("" if ingest else system, sample)
    before = after = initial
    metrics, checkpoints = [], []
    affected: dict[str, list[str]] = {}
    for index, tier in enumerate(plan.chain):
        label = getattr(tier, "label", tier.id)
        stat = stats.get(tier.id)
        current = previous
        if tier.id in view.step_outputs:
            current = _message_cards("" if ingest else system, view.step_outputs[tier.id])
        skipped = tier.id not in safe_ids
        applied = stat is not None and not stat.skipped
        if skipped:
            note = "未声明可安全预览，已跳过"
        elif stat is None and getattr(tier, "requires_history", False) and not any(
            getattr(previous_tier, "manages_history", False) for previous_tier in plan.chain[:index]
        ):
            note = "此步骤需要压缩生成的摘要。请将它拖到历史压缩之后。"
        elif stat is None and getattr(tier, "required_filter", False) and any(
            getattr(t, "manages_history", False) and t.id in stats for t in plan.chain[:index]
        ):
            note = "生成摘要前已执行保护检查，本步没有发现新的匹配内容。"
        elif stat is None:
            note = "本次试跑未触发处理条件，或步骤未返回修改。"
        else:
            note = stat.note or "已执行"
        left, right = _total(previous), _total(current)
        changes, _ = _message_changes(previous, current)
        for change in changes:
            identity = (change["after"] or change["before"])["identity"]
            if identity:
                affected.setdefault(identity, []).append(tier.id)
        metrics.append(
            {
                "cache_note": getattr(tier, "cache_note", "") or {
                    "invalidate": "重写历史后，变化位置起需要重新建立缓存",
                    "preserve": "规则不变时，追加消息可复用已处理前缀",
                    "none": "仅处理新结果" if ingest else "步骤声明不影响前缀",
                }.get(getattr(tier, "cache_impact", ""), ""),
                "changed": len(changes),
                "id": tier.id,
                "label": label,
                "before": left,
                "after": right,
                "delta": right - left,
                "skipped": not applied,
                "preview_skipped": skipped,
                "not_triggered": stat is None,
                "note": note,
                "failed": bool(stat and stat.skipped),
            }
        )
        checkpoints.append({"id": tier.id, "label": label, "tokens": right, "applied": applied})
        if tier.id == selected:
            before, after = previous, current
        previous = current
    if not selected:
        before, after = initial, previous
    retained_users: list[str] = []
    selected_changes, change_counts = _message_changes(before, after, retained_users=retained_users)
    if not selected:
        for change in selected_changes:
            identity = (change["after"] or change["before"])["identity"]
            change["steps"] = affected.get(identity, [])
    return {
        "samples": options if len(options) > 2 else [],
        "sample_choice": choice,
        "sample_note": sample_note,
        "metrics": metrics,
        "checkpoints": checkpoints,
        "input_tokens": _total(initial),
        "output_tokens": _total(previous),
        "selected_before_tokens": _total(before),
        "selected_after_tokens": _total(after),
        "selected_changes": selected_changes,
        "change_counts": change_counts,
        "retained_users": retained_users,
        "failed": False,
        "preview_notice": " ".join(
            f"{m['label']} · {m['note']}" for m in metrics if m["failed"] or m["preview_skipped"]
        ),
        "sample_tokens": _total(previous),
    }


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _total(items):
    return sum(item["tokens"] for item in items)


def _system_tokens(system: str) -> int:
    return base_tokens.per_message_tokens({"role": "system", "content": system})


def _message_cards(system: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    items = []
    if system:
        items.append(
            {
                "id": "system",
                "identity": "system",
                "kind": "system",
                "label": "系统提示",
                "tokens": _system_tokens(system),
                "text": system,
            }
        )
    for index, message in enumerate(messages):
        role = str(message.get("role") or "assistant")
        calls = message.get("tool_calls") or []
        # 压缩插件借用 user 角色承载历史摘录，不能把它与用户原文配对。
        if message.get("_compaction_summary"):
            kind, label = "summary", "历史摘要（自动生成）"
        elif message.get("_hook_event"):
            kind, label = "hook", "钩子通知"
        elif role == "system":
            kind, label = "system", "系统消息"
        elif role == "user":
            kind, label = "user", "用户消息"
        elif role == "tool":
            kind, label = "tool-result", f"工具结果 · {message.get('name') or 'tool'}"
        elif calls:
            kind, label = "tool-call", "工具调用"
        else:
            kind, label = "assistant", "助手回复"

        content = message.get("content")
        if isinstance(content, str):
            text = content
        elif content is not None:
            text = json.dumps(content, ensure_ascii=False, sort_keys=True, default=str)
        else:
            text = ""
        if calls:
            call_labels = []
            for call in calls:
                function = call.get("function") or {}
                name = function.get("name") or "tool"
                arguments = function.get("arguments") or "{}"
                call_labels.append(f"{name}({arguments})")
            text = "\n".join(part for part in (text, *call_labels) if part)
        identity = f"message:{message['id']}" if message.get("id") else ""
        if kind == "summary":
            identity = identity or "compaction_summary"
        elif role == "tool" and message.get("tool_call_id"):
            identity = f"tool:{message['tool_call_id']}"
        elif calls:
            call_ids = [str(call.get("id")) for call in calls if call.get("id")]
            if call_ids:
                identity = f"call:{','.join(call_ids)}"
        items.append(
            {
                "id": f"message-{index}",
                "identity": identity,
                "kind": kind,
                "label": label,
                "tokens": base_tokens.per_message_tokens(message),
                "text": text,
            }
        )
    return items


def _excerpt(item, start, end):
    if item is None:
        return None
    text = item["text"]
    stop = len(text) - end
    changed = text[start:stop]
    if len(changed) > 640:
        changed = f"{changed[:400]}\n… 省略 {len(changed) - 640:,} 字符 …\n{changed[-240:]}"
    return {
        "tokens": item["tokens"],
        "label": item["label"],
        "identity": item.get("identity", ""),
        "kind": item["kind"],
        "length": len(text),
        "prefix": ("…" if start > 70 else "") + text[max(0, start - 70) : start],
        "text": changed,
        "suffix": text[stop : stop + 70] + ("…" if end > 70 else ""),
    }


def _message_changes(
    before: list[dict[str, Any]], after: list[dict[str, Any]], *, retained_users: list[str] | None = None
):
    """按消息序列对齐前后内容，把变化整理成可读的消息级记录。"""

    def key(item: dict[str, Any]) -> str:
        identity = str(item.get("identity") or "")
        if identity:
            return f"{item.get('kind', '')}:{identity}"
        return f"{item['kind']}:{item['label']}:{item['text']}"

    changes: list[dict[str, Any]] = []
    counts = {"modified": 0, "removed": 0, "added": 0, "unchanged": 0}

    def append_change(status: str, left: dict[str, Any] | None, right: dict[str, Any] | None):
        counts[status] += 1
        old = left["text"] if left else ""
        new = right["text"] if right else ""
        # 先比较全文，再围绕变化位置取摘录。避免长结果只显示相同的前几千字。
        start = end = 0
        limit = min(len(old), len(new))
        if old != new:
            while start < limit and old[start] == new[start]:
                start += 1
            while end < limit - start and old[-1 - end] == new[-1 - end]:
                end += 1
        changes.append(
            {
                "status": status,
                "before": _excerpt(left, start, end),
                "after": _excerpt(right, start, end),
            }
        )

    matcher = SequenceMatcher(a=[key(item) for item in before], b=[key(item) for item in after], autojunk=False)
    for tag, left_start, left_end, right_start, right_end in matcher.get_opcodes():
        left_items = before[left_start:left_end]
        right_items = after[right_start:right_end]
        if tag == "equal":
            for left, right in zip(left_items, right_items, strict=True):
                if all(left[k] == right[k] for k in ("label", "tokens", "text")):
                    counts["unchanged"] += 1
                    if retained_users is not None and left["kind"] == "user":
                        retained_users.append(left["text"])
                else:
                    append_change("modified", left, right)
        elif tag == "delete":
            for left in left_items:
                append_change("removed", left, None)
        elif tag == "insert":
            for right in right_items:
                append_change("added", None, right)
        else:
            paired = min(len(left_items), len(right_items))
            for index in range(paired):
                left, right = left_items[index], right_items[index]
                if left["kind"] == right["kind"] and left.get("identity") == right.get("identity"):
                    append_change("modified", left, right)
                else:
                    append_change("removed", left, None)
                    append_change("added", None, right)
            for left in left_items[paired:]:
                append_change("removed", left, None)
            for right in right_items[paired:]:
                append_change("added", None, right)
    return changes, counts
