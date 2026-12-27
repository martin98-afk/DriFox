# -*- coding: utf-8 -*-
"""
llm_chatter widgets - 大模型对话框 UI 组件

[PERF] PEP 562 懒加载：本包原顶层 from-import 全家桶（settings 各卡 +
message_card + engines + provider 插件扫描，合计 ~1s）。任何
`from plugins.qt_frontend.widgets.xxx import ...` 都会先执行本 __init__，导致轻模块也被
迫拉起重链。改为 __getattr__ 按需导入，行为等价（同一模块/符号对象）。
"""

import typing as _typing

_LAZY_IMPORTS: dict[str, tuple[str, str | None]] = {
    # 核心卡片（已迁移到 cards/settings/）
    "BaseSettingsCard":   (".cards.settings.base_settings_card", "BaseSettingsCard"),
    "LLMSettingsCard":    (".cards.settings.llm_settings_card", "LLMSettingsCard"),
    "MemoryCardContent":  (".cards.settings.memory_card", "MemoryCardContent"),
    "ModelConfigCard":    (".cards.settings.model_config_card", "ModelConfigCard"),
    "ProviderEditCard":   (".cards.settings.provider_edit_card", "ProviderEditCard"),
    # 输入区
    "AttachmentChip":     (".bottom_input_area", "AttachmentChip"),
    "SendableTextEdit":   (".bottom_input_area", "SendableTextEdit"),
    # 悬浮组件
    "QuestionFloatingWidget": (".cards.floating.question_floating_widget", "QuestionFloatingWidget"),
    # 对话组件
    "CodingPlanRing":     (".coding_plan_ring", "CodingPlanRing"),
    "ContextUsageRing":   (".context_usage_ring", "ContextUsageRing"),
    "ConversationNodePreview": (".conversation_node_preview", "ConversationNodePreview"),
    "MessageCard":        (".message_card", "MessageCard"),
    "create_welcome_card": (".message_card", "create_welcome_card"),
}


def __getattr__(name: str) -> _typing.Any:
    from .. import dependencies

    if name == "get_message_preview":
        return getattr(dependencies.session_preview, name)
    if name not in _LAZY_IMPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_path, attr_name = _LAZY_IMPORTS[name]
    import importlib as _importlib

    module = _importlib.import_module(module_path, __name__)
    value = module if attr_name is None else getattr(module, attr_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(list(globals()) + list(__all__)))


__all__ = [
    # 核心卡片
    "BaseSettingsCard",
    "LLMSettingsCard",
    "get_message_preview",
    "MessageCard",
    "create_welcome_card",
    "ModelConfigCard",
    # 悬浮组件
    "QuestionFloatingWidget",
    "MemoryCardContent",
    "ProviderEditCard",
    "AttachmentChip",
    "SendableTextEdit",
    "CodingPlanRing",
    "ContextUsageRing",
    "ConversationNodePreview",
]
