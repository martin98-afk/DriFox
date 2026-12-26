# -*- coding: utf-8 -*-
"""插件 SDK — 插件层唯一允许依赖的主程序共享面（静态型）。

分层（详见 docs/plugins/capabilities.md）：

- **静态型**（本文件）：常量 / 枚举 / dataclass / 纯函数 / 可继承 QWidget 基类。
  无宿主运行时依赖，import 期即可使用。
- **能力型**（``ctx["capabilities"]``）：需要宿主运行时状态、有副作用的动作。
- **注册型**（``register_*`` 扩展点）：插件加载期向宿主登记。

收录判定（三条全中才收）：
1. 无宿主运行时依赖（不需要窗口 / session / 全局配置实例）
2. 是常量、枚举、dataclass、纯函数，或可直接继承的 QWidget 基类
3. 至少有一个插件实际在用

**稳定性分级**
--------------
收录符号默认**稳定**：主程序保证它存在于本模块、签名与语义不变；要改就得
先改这里并在 CHANGELOG 记破坏性变更。插件只应依赖 ``app.plugins.sdk`` 与
``ctx["capabilities"]``，不 import 主程序内部模块——那样主程序一重构插件就炸，
而 sdk 是显式契约面，破坏前有地方拦。

未列入 ``_STABLE`` 的符号标为 **provisional（临时）**：签名可能随主程序内部
实现调整，插件可用但别写进长期逻辑；主程序侧要收敛它们。

自检：

```python
from app.plugins.sdk import sdk_stability
print(sdk_stability("ToolResult"))   # 'stable'
```

**按需加载**：本模块用 PEP 562 模块级 ``__getattr__`` 延迟取符号。只用到
纯函数（如 ``estimate_tokens``）的插件不会被迫拉起 Qt 栈——实测
``import app.plugins.sdk`` 仅 +1 个模块，取纯值符号仍不导入 QtWidgets。

非法 import（由 tools/plugin_import_guard.py 检查）：
- 只允许 app.plugins.contracts / app.plugins.registries /
  app.plugins.managers.plugin_config_store / app.plugins.sdk
"""

from __future__ import annotations

import importlib
from typing import Any

# 符号 → (来源模块, 模块内符号名)
_SYMBOLS: dict[str, tuple[str, str]] = {
    # 原生 PyQt5 控件通过 SDK 按需加载，插件无需导入宿主内部模块。
    "Action": ("app.ui.menus", "Action"),
    "AppIcon": ("app.utils.app_icon", "AppIcon"),
    "BodyLabel": ("app.ui.controls", "BodyLabel"),
    "CaptionLabel": ("app.ui.controls", "CaptionLabel"),
    "CardSeparator": ("app.ui.cards", "CardSeparator"),
    "CardWidget": ("app.ui.cards", "CardWidget"),
    "CheckBox": ("app.ui.controls", "CheckBox"),
    "CheckableMenu": ("app.ui.menus", "CheckableMenu"),
    "ComboBox": ("app.ui.controls", "ComboBox"),
    "EditableComboBox": ("app.ui.controls", "EditableComboBox"),
    "ExpandSettingCard": ("app.ui.cards", "ExpandSettingCard"),
    "FlowLayout": ("app.widgets.flow_layout", "FlowLayout"),
    "FormDialog": ("app.ui.dialogs", "FormDialog"),
    "HyperlinkButton": ("app.ui.controls", "HyperlinkButton"),
    "IconWidget": ("app.ui.icon", "IconWidget"),
    "IndeterminateProgressBar": ("app.ui.controls", "IndeterminateProgressBar"),
    "IndeterminateProgressRing": ("app.ui.controls", "IndeterminateProgressRing"),
    "InfoBar": ("app.ui.info_bar", "InfoBar"),
    "InfoBarIcon": ("app.ui.info_bar", "InfoBarIcon"),
    "InfoBarPosition": ("app.ui.info_bar", "InfoBarPosition"),
    "LineEdit": ("app.ui.controls", "LineEdit"),
    "MaskDialogBase": ("app.ui.dialogs", "MaskDialogBase"),
    "PasswordLineEdit": ("app.ui.controls", "PasswordLineEdit"),
    "PrimaryPushButton": ("app.ui.controls", "PrimaryPushButton"),
    "PushButton": ("app.ui.controls", "PushButton"),
    "RadioButton": ("app.ui.controls", "RadioButton"),
    "ScrollArea": ("app.ui.controls", "ScrollArea"),
    "SearchLineEdit": ("app.ui.controls", "SearchLineEdit"),
    "SegmentedWidget": ("app.ui.controls", "SegmentedWidget"),
    "SimpleCardWidget": ("app.ui.cards", "SimpleCardWidget"),
    "SingleDirectionScrollArea": ("app.ui.controls", "SingleDirectionScrollArea"),
    "SpinBox": ("app.ui.controls", "SpinBox"),
    "StrongBodyLabel": ("app.ui.controls", "StrongBodyLabel"),
    "SwitchButton": ("app.ui.controls", "SwitchButton"),
    "TextEdit": ("app.ui.controls", "TextEdit"),
    "TextLabel": ("app.ui.controls", "TextLabel"),
    "ThemeIcon": ("app.ui.icon", "ThemeIcon"),
    "ToolButton": ("app.ui.controls", "ToolButton"),
    "TransparentPushButton": ("app.ui.controls", "TransparentPushButton"),
    "TransparentToolButton": ("app.ui.controls", "TransparentToolButton"),
    "install_fast_wheel": ("app.utils.scroll_tuning", "install_fast_wheel"),
    "isDarkTheme": ("app.ui.config", "isDarkTheme"),
    "on_theme_changed": ("app.ui.config", "on_theme_changed"),

    # ── 常量 / 纯函数（无 Qt） ──
    "WebView": ("app.widgets.plugin_webview", "WebView"),
    "PARAM_SCHEMA": ("app.constants", "PARAM_SCHEMA"),
    "provider_quota_exclude_keys": ("app.constants", "provider_quota_exclude_keys"),
    "StreamingLineCounter": ("app.core.tools.tool_arg_lines", "StreamingLineCounter"),
    "LINE_ESTIMATE_STEP": ("app.core.tools.tool_arg_lines", "LINE_ESTIMATE_STEP"),
    "build_progress_payload": ("app.core.tools.tool_arg_lines", "build_progress_payload"),
    "extract_partial_path": ("app.core.tools.tool_arg_lines", "extract_partial_path"),
    "should_emit_progress": ("app.core.tools.tool_arg_lines", "should_emit_progress"),
    "append_text_block": ("app.core.conversation.message_content", "append_text_block"),
    "messages_to_responses_input": ("app.core.conversation.message_content", "messages_to_responses_input"),
    "tools_to_responses": ("app.core.conversation.message_content", "tools_to_responses"),
    "extract_reasoning_delta": ("app.core.conversation.message_content", "extract_reasoning_delta"),
    "create_agent_manager": ("app.core.conversation.agent", "create_agent_manager"),
    "get_model_capabilities": ("app.core.modelmeta.model_capabilities", "get_model_capabilities"),
    "normalize_reasoning_effort": (
        "app.core.modelmeta.model_capabilities",
        "normalize_reasoning_effort",
    ),
    "resolve_model_capabilities": (
        "app.core.modelmeta.model_capabilities",
        "resolve_model_capabilities",
    ),
    "get_provider_profile": ("app.core.modelmeta.provider_profile", "get_provider_profile"),
    "detect_provider_family": ("app.core.modelmeta.provider_profile", "detect_provider_family"),
    "resolve_context_limit": ("app.core.modelmeta.model_capabilities", "resolve_context_limit"),
    "resolve_max_output_tokens": ("app.core.modelmeta.model_capabilities", "resolve_max_output_tokens"),
    "estimate_tokens": ("app.core.infra.token_estimator", "estimate_tokens"),
    "count_messages_tokens": ("app.core.infra.token_estimator", "count_messages_tokens"),
    "clear_cache": ("app.core.infra.message_identity", "clear_cache"),
    "build_model_http_client": ("app.utils.model_http", "build_model_http_client"),
    "build_openai_client": ("app.utils.http_client", "build_openai_client"),
    "chat_completion_text": ("app.utils.http_client", "chat_completion_text"),
    "format_relative_time": ("app.utils.session_preview", "format_relative_time"),
    "retarget": ("app.utils.motion", "retarget"),
    "normalize_tool_name": ("app.plugins.sdk_tool_registry", "normalize_tool_name"),
    # ── 设计 token ──
    "Colors": ("app.utils.design_tokens", "Colors"),
    "qcolor_from_token": ("app.utils.design_tokens", "qcolor_from_token"),
    "readable_text_on": ("app.utils.design_tokens", "readable_text_on"),
    "font_size_css": ("app.utils.design_tokens", "font_size_css"),
    "get_unified_scrollbar_style": ("app.utils.design_tokens", "get_unified_scrollbar_style"),
    "make_card_content_opaque": ("app.utils.design_tokens", "make_card_content_opaque"),
    "card_container_surface_color": ("app.utils.design_tokens", "card_container_surface_color"),
    "refresh_field_styles": ("app.ui.controls", "refresh_field_styles"),
    "scale_font_size": ("app.utils.design_tokens", "scale_font_size"),
    "get_ui_font_size": ("app.utils.design_tokens", "get_ui_font_size"),
    "apply_font_size_to_widget": ("app.utils.design_tokens", "apply_font_size_to_widget"),
    "scale_icon_size": ("app.utils.design_tokens", "scale_icon_size"),
    "Animations": ("app.utils.design_tokens", "Animations"),
    "Shadows": ("app.utils.design_tokens", "Shadows"),
    "BorderRadius": ("app.utils.design_tokens", "BorderRadius"),
    # ── 数据契约 / 纯工具 ──
    "ExternalSubAgentExecutor": ("app.core.workers.subagent_worker", "ExternalSubAgentExecutor"),
    "ToolResult": ("app.tools.result", "ToolResult"),
    "local_sentence_vectors": ("app.tools.capability_embeddings", "local_sentence_vectors"),
    "CapabilityIndex": ("app.tools.capability_index", "CapabilityIndex"),
    "TurnSnapshots": ("app.core.tools.turn_snapshot", "TurnSnapshots"),
    "GitWorktreeDetector": ("app.utils.git_worktree", "GitWorktreeDetector"),
    "WorktreeInfo": ("app.utils.git_worktree", "WorktreeInfo"),
    "get_project_color": ("app.utils.project_meta", "get_project_color"),
    "extract_project_initials": ("app.utils.project_meta", "extract_project_initials"),
    "get_message_preview": ("app.utils.session_preview", "get_message_preview"),
    "alpha_tint": ("app.utils.project_meta", "_alpha_tint"),
    "bind_theme_qss": ("app.utils.theme_style", "bind_theme_qss"),
    "replay_theme_qss": ("app.utils.theme_style", "replay_theme_qss"),
    # ── 宿主工具函数（导入 utils 会拉 Qt，按需加载） ──
    "get_app_data_dir": ("app.utils.utils", "get_app_data_dir"),
    "get_font_family_css": ("app.utils.utils", "get_font_family_css"),
    "get_icon": ("app.utils.utils", "get_icon"),
    "get_unified_font": ("app.utils.utils", "get_unified_font"),
    # ── 可继承 UI 基类 ──
    "BoundedLRUCache": ("app.widgets._bounded_caches", "_BoundedLRUCache"),
    "ChoiceList": ("app.widgets.choice_list", "ChoiceList"),
    "ChoiceSearch": ("app.widgets.choice_list", "ChoiceSearch"),
    "add_tray_actions": ("app.widgets.project_tray", "add_tray_actions"),
    "position_tray_menu": ("app.widgets.project_tray", "position_tray_menu"),
    "WorkspaceSelector": ("app.widgets.workspace_selector", "WorkspaceSelector"),
    "InlinePanelStyle": ("app.widgets.inline_panel_style", "InlinePanelStyle"),
    "InlinePanelHeader": ("app.widgets.inline_disclosure", "InlinePanelHeader"),
    "DisclosureButton": ("app.widgets.inline_disclosure", "DisclosureButton"),
    "DisclosureMotion": ("app.widgets.inline_disclosure", "DisclosureMotion"),
    "LoopTimer": ("app.utils.motion", "LoopTimer"),
    "StatusDot": ("app.widgets.status_dot", "StatusDot"),
    "RotatingIcon": ("app.widgets.cards.floating.sub_agent_compact_widget", "_RotatingIcon"),
    "parse_color": ("app.utils.color_parse", "parse_color"),
    "opaque_surface_color": ("app.utils.design_tokens", "opaque_surface_color"),
    "is_light_theme": ("app.utils.theme_manager", "is_light_theme"),
    "ElidedLabel": ("app.widgets.elided_label", "_ElidedLabel"),
    "SquareAvatar": ("app.widgets.square_avatar", "_SquareAvatar"),
    "EmptyHint": ("app.widgets._workbench_helpers", "_EmptyHint"),
    "SectionHeader": ("app.widgets._workbench_helpers", "_SectionHeader"),
    "SingleInputDialog": ("app.widgets.common_dialogs", "SingleInputDialog"),
    "CustomTabButton": ("app.widgets.custom_title_bar", "CustomTabButton"),
    "style_if_changed": ("app.widgets.hover_style_guard", "style_if_changed"),
    "ConfirmDialog": ("app.widgets.common_dialogs", "ConfirmDialog"),
    "ContainerType": ("app.widgets.cards.card_manager", "ContainerType"),
    # ── 工具注册表访问门面（经能力池，不直连 app.tools.registry） ──
    "tool_registry_api": ("app.plugins.sdk_tool_registry", "tool_registry_api"),
    "RegistryProxy": ("app.plugins.sdk_tool_registry", "RegistryProxy"),
    # ── 纯函数：工具摘要工厂（无依赖） ──
    "make_summarize_from_preview": ("app.tools.registry", "make_summarize_from_preview"),
    # ── 工具危险分级（纯函数 + 常量，无宿主依赖） ──
    "classify_tool_danger": ("app.tools.tool_classifier", "classify_tool_danger"),
    "check_restricted_write": ("app.tools.sandbox", "check_restricted_write"),
    "classify_command": ("app.tools.command_safety", "classify_command"),
    "needs_shell": ("app.tools.command_safety", "needs_shell"),
    "ProcessJob": ("app.tools.process_job", "ProcessJob"),
    "run_safe": ("app.tools.command_safety", "run_safe"),
    "run_with_shell": ("app.tools.command_safety", "run_with_shell"),
    "DANGER_SAFE": ("app.tools.tool_classifier", "DANGER_SAFE"),
    # ── 能力池解析入口（无 ctx 的后台线程 / 工具里取能力） ──
    "caps_for": ("app.plugins.capabilities.resolve", "caps_for"),
    "pool_for": ("app.plugins.capabilities.resolve", "pool_for"),
    "declared_for": ("app.plugins.capabilities.resolve", "declared_for"),
    # ── 渲染辅助（HTML 转义 / 全局字体 / diff 摘要，纯函数无宿主依赖） ──
    "html_escape": ("html", "escape"),
    "global_font_family": ("app.utils.design_tokens", "_get_global_font"),
    "unescape_newlines": ("app.widgets.render_helpers", "_unescape_newlines"),
    "summarize_diff": ("app.widgets.render_helpers", "_summarize_diff"),
    "render_diff_preview": ("app.widgets.render_helpers", "_render_diff_preview"),
    # ── IM 网关平台契约（adapters 子类化基类 + 数据结构 + 宿主侧访问器） ──
    # 零 Qt 依赖：base 只用 asyncio/abc/dataclasses/enum/pathlib/loguru。
    # gateway_access 是宿主唯一取用入口，取不到返回 None，调用方按「网关不可用」降级。
    "BasePlatformAdapter": ("app.gateway.base", "BasePlatformAdapter"),
    "MessageEvent": ("app.gateway.base", "MessageEvent"),
    "MessageType": ("app.gateway.base", "MessageType"),
    "SendResult": ("app.gateway.base", "SendResult"),
    "ChatInfo": ("app.gateway.base", "ChatInfo"),
    "MessageHandler": ("app.gateway.base", "MessageHandler"),
    "get_gateway_data_dir": ("app.gateway.base", "get_gateway_data_dir"),
    "get_cache_dir": ("app.gateway.base", "get_cache_dir"),
    "get_gateway_service": ("app.core.services.gateway_access", "get_gateway_service"),
    "get_platform_manager": ("app.core.services.gateway_access", "get_platform_manager"),
    "shutdown_gateway_service": ("app.core.services.gateway_access", "shutdown_gateway_service"),
    # ── 群历史存储（网关插件的群聊上下文） ──
    "get_group_history_store": ("app.gateway.group_history", "get_group_history_store"),
    # ── 主题单例（插件订阅主题刷新、读当前主题） ──
    "theme_manager": ("app.utils.theme_manager", "theme_manager"),
    # ── 窗口注册表（插件枚举存活窗口） ──
    "alive_window_instances": ("app.core.infra.window_registry", "alive_window_instances"),
    # ── UI 事件总线（插件订阅宿主事件） ──
    "UIEventBus": ("app.core.infra.ui_event_bus", "UIEventBus"),
    "EV_WELCOME_TAB_REFRESHED": ("app.core.infra.ui_event_bus", "EV_WELCOME_TAB_REFRESHED"),
    "EV_PROJECT_CHANGED": ("app.core.infra.ui_event_bus", "EV_PROJECT_CHANGED"),
    "EV_THEME_CHANGED": ("app.core.infra.ui_event_bus", "EV_THEME_CHANGED"),
    "EV_PLUGIN_ENTRIES_CHANGED": ("app.core.infra.ui_event_bus", "EV_PLUGIN_ENTRIES_CHANGED"),
    # ── 团队与模板（插件读团队/模板状态） ──
    "TeamManager": ("app.core.team.team_manager", "TeamManager"),
    "TemplateManager": ("app.core.team.template_manager", "TemplateManager"),
    # ── 服务商 UI 元数据（纯函数） ──
    "get_family": ("app.utils.provider_ui_meta", "get_family"),
    # ── 宿主重启（插件更新后需要） ──
    "restart_application": ("app.utils.app_restart", "restart_application"),
    # ── 主窗口（插件取 Dialog 父窗口 / 切 tab / 铺满遮罩） ──
    "TabManagerWindow": ("app.widgets.tab_manager_window", "TabManagerWindow"),
    # ── 斜杠命令处理器注册表（插件注册 function 类型命令的实现） ──
    "FunctionCommandHandlers": ("app.core.commands.builtin_commands", "FunctionCommandHandlers"),
    # ── 插件根目录（插件定位自己的安装位置 / 遍历其他插件） ──
    "plugin_roots": ("app.plugins.loaders._roots", "plugin_roots"),
    # ── 跨线程 UI 通知（后台线程安全地投递到主线程） ──
    "post_to_main": ("app.utils.info_bar_guard", "post_to_main"),
    # ── 服务商请求头解析（自建 transport/adapter 时必需，否则缺头 400） ──
    "resolve_extra_headers": ("app.core.modelmeta.provider_profile", "resolve_extra_headers"),
    # ── 成果条目归一化（插件往成果栏推自定义条目时用） ──
    "normalize_artifact_items": ("app.core.conversation.message_content", "normalize_artifact_items"),
    # ── 本地 MCP 网关（插件调进程内 MCP server） ──
    "get_gateway": ("app.core.services.local_mcp_gateway", "get_gateway"),
    # ── 上下文阈值配置读取（纯函数读配置，不持有 Settings 实例） ──
    "cfg_ratio": ("app.core.context.config", "cfg_ratio"),
    "offload_skip_tools": ("app.core.context.config", "offload_skip_tools"),
    "prune_tool_result": ("app.core.context.tool_prune", "prune_tool_result"),
    "resolve_tool_result_max_len": ("app.core.context.tool_prune", "resolve_tool_result_max_len"),
    "prune_skip_tools": ("app.core.context.config", "prune_skip_tools"),
    "cfg_int": ("app.core.context.config", "cfg_int"),
    # ── Skill 元数据查询（纯函数，不触发 Skill 加载） ──
    "load_skill": ("app.utils.utils", "load_skill"),
    "get_local_skills": ("app.utils.utils", "get_local_skills"),
    "get_skill_by_name": ("app.utils.utils", "get_skill_by_name"),
    # ── 插件贡献注册表（能力池：动态技能源/命令/智能体） ──
    "contribution_registry": (
        "app.plugins.registries.contribution_registry",
        "ContributionRegistry",
    ),
}

__all__ = sorted(_SYMBOLS)

# ── 稳定性分级 ──────────────────────────────────────────────
# 稳定面：主程序承诺不改签名/语义，破坏前必须在 CHANGELOG 记破坏性变更。
# 未列入的符号为 provisional（临时收录，签名可能随内部实现调整）。
_STABLE: frozenset[str] = frozenset(
    {
        # 数据契约（跨进程/跨插件序列化依赖它们）
        "ToolResult",
        "PARAM_SCHEMA",
        "ContainerType",
        # 纯函数：工具参数 / 模型能力 / token 估算
        "LINE_ESTIMATE_STEP",
        "build_progress_payload",
        "extract_partial_path",
        "should_emit_progress",
        "get_model_capabilities",
        "normalize_reasoning_effort",
        "resolve_model_capabilities",
        "get_provider_profile",
        "estimate_tokens",
        "count_messages_tokens",
        "make_summarize_from_preview",
        "classify_tool_danger",
        "DANGER_SAFE",
        # 设计 token（UI 一致性依赖）
        "Colors",
        "qcolor_from_token",
        "readable_text_on",
        "font_size_css",
        "get_unified_scrollbar_style",
        "make_card_content_opaque",
        "card_container_surface_color",
        "refresh_field_styles",
        "scale_font_size",
        "scale_icon_size",
        "Animations",
        "Shadows",
        "BorderRadius",
        # 路径 / 时间 / 项目元数据
        "get_app_data_dir",
        "get_project_color",
        "alpha_tint",
        "format_relative_time",
        "bind_theme_qss",
        "retarget",
        "normalize_tool_name",
        # 工具注册表门面（能力池投影，签名由 tool.read 契约定）
        "tool_registry_api",
        "RegistryProxy",
        # 能力池解析入口
        "caps_for",
        "pool_for",
        "declared_for",
        # 渲染辅助
        "html_escape",
        "global_font_family",
        "unescape_newlines",
        "summarize_diff",
        "render_diff_preview",
        # 上下文阈值 / Skill 查询
        "cfg_ratio",
        "cfg_int",
        "offload_skip_tools",
        "prune_skip_tools",
        "prune_tool_result",
        "resolve_tool_result_max_len",
        "load_skill",
        "get_local_skills",
        "get_skill_by_name",
        # 模型能力补充面
        "detect_provider_family",
        "resolve_context_limit",
        "resolve_max_output_tokens",
        # 智能体工厂（单例，签名稳定）
        "create_agent_manager",
        # 命令安全（纯函数）
        "check_restricted_write",
        "classify_command",
        "needs_shell",
        "run_safe",
        "run_with_shell",
        # 字体 / 主题 / worktree / 消息预览
        "get_ui_font_size",
        "apply_font_size_to_widget",
        "replay_theme_qss",
        "GitWorktreeDetector",
        "TurnSnapshots",
        "WorktreeInfo",
        "get_message_preview",
        "extract_project_initials",
        "append_text_block",
        "extract_reasoning_delta",
        "messages_to_responses_input",
        "tools_to_responses",
        "clear_cache",
        "provider_quota_exclude_keys",
        # IM 网关平台契约（adapters 必须继承 BasePlatformAdapter，否则运行时拒绝加载）
        "BasePlatformAdapter",
        "MessageEvent",
        "MessageType",
        "SendResult",
        "ChatInfo",
        "MessageHandler",
        "get_gateway_data_dir",
        "get_cache_dir",
        "get_gateway_service",
        "get_platform_manager",
        "shutdown_gateway_service",
        "get_group_history_store",
        # 主题 / 事件总线 / 窗口注册 / 团队（插件订阅宿主状态）
        "theme_manager",
        "alive_window_instances",
        "UIEventBus",
        "EV_WELCOME_TAB_REFRESHED",
        "EV_PROJECT_CHANGED",
        "EV_THEME_CHANGED",
        "EV_PLUGIN_ENTRIES_CHANGED",
        "TeamManager",
        "TemplateManager",
        "get_family",
        "restart_application",
        "TabManagerWindow",
        "FunctionCommandHandlers",
        "plugin_roots",
        "post_to_main",
        "resolve_extra_headers",
        "normalize_artifact_items",
        "get_gateway",
    }
)

# 注：build_openai_client / chat_completion_text 刻意留在 stable 之外（provisional）。
# 它们只负责「构造裸 client」——服务商动态请求头（OpenCode 的 x-opencode-session、
# CodeBuddy 的 OAuth token、BCE Basic）由 worker 侧 resolve_extra_headers 注入，
# 插件自建 client 拿不到这一层，缺头即 400（system-question 代答实测）。
# 插件要「一次补全」走能力池 model.complete；只有服务商 adapter 实现才该直接用它。


def sdk_stability(name: str) -> str:
    """符号的稳定性等级：``stable`` / ``provisional`` / ``unknown``。"""
    if name not in _SYMBOLS:
        return "unknown"
    return "stable" if name in _STABLE else "provisional"


def __getattr__(name: str) -> Any:
    """PEP 562：首次访问时导入并缓存（后续走 globals() 直接命中）。"""
    entry = _SYMBOLS.get(name)
    if entry is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, symbol = entry
    value = getattr(importlib.import_module(module_name), symbol)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(list(globals()) + __all__)
