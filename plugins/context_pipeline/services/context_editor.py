"""桌面流水线编辑和试跑。当前策略由对话插件解析，试跑不改写输入和已生效布局。"""

from copy import deepcopy

from ..registries.context_policy_registry import ContextPolicyRegistry, ordered_tiers

from .context_preview import draft_changes, percent_value, project_sample, thresholds

__all__ = [
    "skill_budget", "draft_changes", "percent_value", "project_sample", "thresholds", "apply_layout",
    "describe", "get_layout", "ordered_tiers", "preview", "review_input", "tiers",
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
