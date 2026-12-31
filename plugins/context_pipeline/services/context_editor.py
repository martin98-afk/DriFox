"""桌面流水线编辑和试跑。当前策略由对话插件解析，试跑不改写输入和已生效布局。"""

from copy import deepcopy

from ..registries.context_policy_registry import ContextPolicyRegistry, ordered_tiers

__all__ = ["apply_layout", "describe", "get_layout", "ordered_tiers", "preview", "review_input", "tiers"]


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
