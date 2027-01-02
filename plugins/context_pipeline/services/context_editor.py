"""桌面流水线编辑和试跑。当前策略由对话插件解析，试跑不改写输入和已生效布局。"""

from copy import deepcopy
from dataclasses import replace

from ..registries.context_policy_registry import ContextPolicyRegistry, ordered_tiers

from .context_preview import draft_changes, percent_value, project_sample, thresholds

__all__ = [
    "skill_budget", "draft_changes", "percent_value", "project_sample", "thresholds", "apply_layout",
    "describe", "get_layout", "stage_rows", "toggle_tier", "reorder_tiers", "move_tier", "threshold_changes", "preview", "review_input", "tiers",
]


def skill_budget(enabled, all_skills):
    from ..dependencies import base_tokens

    enabled = enabled or []
    if not enabled:
        return 0
    enabled_names = set(enabled)
    parts = [
        "\n\n## 偏好技能\n"
        "下面的描述供选择技能。已有技能正文（含 /技能名 自动注入）时直接执行。"
        "用户点名或项目要求的技能，仅在上下文缺少正文时调用 skill 加载；"
        "其余按当前任务需要选用，常规问答和预期明确的修复可直接完成。\n"
    ]
    for skill in all_skills:
        if skill["name"] in enabled_names:
            display_name = skill.get("qualified_name", skill["name"])
            parts.append(f"\n### {display_name}\n{skill.get('description', '')}\n")
    content = "\n".join(parts) if len(parts) > 1 else ""
    return base_tokens.estimate_tokens(content)


def get_layout():
    return ContextPolicyRegistry.get_instance().layout


def tiers():
    return ContextPolicyRegistry.get_instance().tiers()


def describe(stage, layout):
    return ContextPolicyRegistry.get_instance().describe(stage, layout)


def apply_layout(layout):
    return ContextPolicyRegistry.get_instance().apply_layout(layout)


def review_input(text: str) -> str:
    for tier in ContextPolicyRegistry.get_instance().resolve_chain("send"):
        review = getattr(tier, "review_input", None)
        if callable(review):
            reviewed = review(text)
            if not isinstance(reviewed, str):
                raise TypeError("输入复核必须返回纯文本")
            text = reviewed
    return text


def preview(stage, plan, messages, config, system, artifact_root=None):
    """只执行允许试跑的步骤，入库预览必须传入临时目录。"""
    from ..core.context.pipeline import ContextPipeline

    ingest = stage == "ingest"
    if ingest and artifact_root is None:
        raise ValueError("入库试跑缺少隔离目录")
    sample = [m for m in messages if m["role"] == "tool"] if ingest else messages
    chain = [t for t in plan.chain if getattr(t, "preview_safe", not ingest) is True]
    pipeline = ContextPipeline()
    view = pipeline._build_view(
        deepcopy(sample), config, stage, system_content="" if ingest else system, resolver=plan.resolver
    )
    view.step_outputs = {}
    if ingest:
        view.session_id = "context-preview"
        view.artifact_root = artifact_root
    pipeline.run(view, chain)
    return sample, {tier.id for tier in chain}, view


def _addition(stage, layout, plan, key):
    if key not in plan.tiers or stage not in plan.tiers[key][0].stages:
        return None, ""
    active = [tier.id for tier in plan.chain]
    rest = [item for item in layout.order if item not in active and item != key]
    ordered = ordered_tiers([*plan.chain, plan.tiers[key][0]], active)
    proposed = replace(
        layout, excluded=tuple(item for item in layout.excluded if item != key),
        order=tuple(rest + [tier.id for tier in ordered]),
    )
    result = describe(stage, proposed)
    accepted = any(tier.id == key for tier in result.chain)
    return proposed if accepted else None, result.inactive.get(key, plan.inactive.get(key, ""))


def toggle_tier(stage, layout, key):
    plan = describe(stage, layout)
    if any(tier.id == key for tier in plan.chain):
        return replace(layout, excluded=tuple(sorted((*layout.excluded, key)))), "removed"
    proposed, _ = _addition(stage, layout, plan, key)
    return (proposed, "added") if proposed is not None else (layout, "rejected")


def _checked_order(stage, layout, ids):
    rest = [item for item in layout.order if item not in ids]
    proposed = replace(layout, order=tuple(rest + ids))
    if [tier.id for tier in describe(stage, proposed).chain] != ids:
        return layout, "blocked"
    return proposed, "accepted"


def reorder_tiers(stage, layout, requested):
    """拖拽只允许重排当前阶段的完整运行链，不能借此增删模块。"""
    active = [tier.id for tier in describe(stage, layout).chain]
    if len(requested) != len(active) or set(requested) != set(active):
        return layout, "invalid"
    return _checked_order(stage, layout, list(requested))


def _move(stage, layout, active, index, delta):
    target = index + delta
    if not 0 <= target < len(active):
        return layout, "invalid"
    swapped = active.copy()
    swapped[index], swapped[target] = swapped[target], swapped[index]
    return _checked_order(stage, layout, swapped)


def move_tier(stage, layout, key, delta):
    active = [tier.id for tier in describe(stage, layout).chain]
    if key not in active:
        return layout, "invalid"
    return _move(stage, layout, active, active.index(key), delta)


def stage_rows(stage, layout):
    """展示和编辑共用加入、交换校验。每对相邻步骤只试算一次。"""
    plan = describe(stage, layout)
    active = [tier.id for tier in plan.chain]
    swaps = [False] + [
        _move(stage, layout, active, i, 1)[1] == "accepted" for i in range(len(active) - 1)
    ] + [False]
    inactive = sorted(
        (tier for tier, _ in plan.tiers.values() if tier.id not in active and stage in tier.stages),
        key=lambda tier: tier.order,
    )
    rows = []
    for index, tier in enumerate([*plan.chain, *inactive]):
        enabled = index < len(active)
        proposal, reason = (None, "") if enabled else _addition(stage, layout, plan, tier.id)
        if reason.startswith("由 "):
            for other in plan.chain:
                if tier.id in getattr(other, "replaces", ()):
                    reason = f"由「{other.label}」替代"
        rows.append({
            "id": tier.id, "label": getattr(tier, "label", tier.id), "description": getattr(tier, "description", ""),
            "active": enabled, "enabled": tier.id not in layout.excluded,
            "can_up": enabled and swaps[index], "can_down": enabled and swaps[index + 1],
            "can_add": proposal is not None, "source": plan.tiers[tier.id][1], "reason": reason,
        })
    return rows


def threshold_changes(values, saved):
    changes = {}
    for key, value in values.items():
        plugin, _, field = key.partition("::")
        if plugin and field and value != saved.get(key):
            changes.setdefault(plugin, {})[field] = str(value)
    return changes
