# -*- coding: utf-8 -*-
"""从真实模块提取 SDK 稳定符号的签名与用途，生成 API 参考文档。

数据源：app/plugins/sdk.py 的 _SYMBOLS / _STABLE，以及各符号的真实实现。
不手写描述——全部取自 inspect.signature 与 docstring，保证与实现同源。
"""
from __future__ import annotations

import importlib
import inspect
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.plugins.sdk import _STABLE, _SYMBOLS  # noqa: E402

# 分组：按符号用途归类（顺序即文档顺序）
GROUPS: list[tuple[str, str, list[str]]] = [
    (
        "数据契约与结果类型",
        "跨进程/跨插件序列化依赖的结构体。传数据、返结果都用它们。",
        ["ToolResult", "PARAM_SCHEMA", "ContainerType", "TurnSnapshots", "WorktreeInfo", "GitWorktreeDetector"],
    ),
    (
        "IM 网关平台",
        "写网关插件（接微信/飞书/Telegram 等）必须用。适配器继承 `BasePlatformAdapter`。",
        [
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
        ],
    ),
    (
        "token 与模型能力",
        "算 token、查模型上下文窗口、判服务商家族。写适配器与上下文策略用。",
        [
            "estimate_tokens",
            "count_messages_tokens",
            "get_model_capabilities",
            "resolve_model_capabilities",
            "normalize_reasoning_effort",
            "get_provider_profile",
            "detect_provider_family",
            "resolve_context_limit",
            "resolve_max_output_tokens",
        ],
    ),
    (
        "工具注册与参数",
        "工具插件声明参数、报进度、算危险等级、生成摘要用。",
        [
            "tool_registry_api",
            "RegistryProxy",
            "normalize_tool_name",
            "classify_tool_danger",
            "DANGER_SAFE",
            "make_summarize_from_preview",
            "LINE_ESTIMATE_STEP",
            "build_progress_payload",
            "extract_partial_path",
            "should_emit_progress",
        ],
    ),
    (
        "能力池入口",
        "无 ctx 场景（后台线程/独立弹窗/工具）取能力用。",
        ["caps_for", "pool_for", "declared_for"],
    ),
    (
        "设计 token 与样式",
        "插件 UI 跟随宿主主题/字号/圆角/阴影时用。**不要硬编码颜色和字号。**",
        [
            "Colors",
            "qcolor_from_token",
            "readable_text_on",
            "font_size_css",
            "scale_font_size",
            "scale_icon_size",
            "get_ui_font_size",
            "apply_font_size_to_widget",
            "global_font_family",
            "get_font_family_css",
            "get_unified_font",
            "Animations",
            "Shadows",
            "BorderRadius",
            "get_unified_scrollbar_style",
            "make_card_content_opaque",
            "card_container_surface_color",
            "opaque_surface_color",
            "bind_theme_qss",
            "replay_theme_qss",
            "style_if_changed",
            "retarget",
        ],
    ),
    (
        "主题与窗口",
        "订阅主题变化、取 Dialog 父窗口、遍历存活窗口。",
        [
            "theme_manager",
            "is_light_theme",
            "TabManagerWindow",
            "alive_window_instances",
            "UIEventBus",
            "EV_WELCOME_TAB_REFRESHED",
            "EV_PROJECT_CHANGED",
            "EV_THEME_CHANGED",
        ],
    ),
    (
        "可继承 UI 控件",
        "插件自绘界面时直接继承，天然跟随宿主主题。",
        [
            "ElidedLabel",
            "SquareAvatar",
            "EmptyHint",
            "SectionHeader",
            "DisclosureButton",
            "CustomTabButton",
            "BoundedLRUCache",
            "ConfirmDialog",
            "SingleInputDialog",
            "parse_color",
            "get_icon",
        ],
    ),
    (
        "渲染与文本",
        "工具/卡片自定义渲染时用。HTML 必须转义。",
        [
            "html_escape",
            "unescape_newlines",
            "summarize_diff",
            "render_diff_preview",
            "get_message_preview",
            "append_text_block",
            "extract_reasoning_delta",
            "messages_to_responses_input",
            "tools_to_responses",
            "normalize_artifact_items",
        ],
    ),
    (
        "路径与项目元数据",
        "取插件数据目录、项目颜色、相对时间。",
        [
            "get_app_data_dir",
            "plugin_roots",
            "get_project_color",
            "extract_project_initials",
            "format_relative_time",
            "alpha_tint",
        ],
    ),
    (
        "技能查询",
        "插件管理/展示技能时用，不触发技能正文加载。",
        ["get_local_skills", "load_skill", "get_skill_by_name"],
    ),
    (
        "上下文阈值配置",
        "写上下文 tier 时读配置。**阈值必须外置，不能硬编码。**",
        [
            "cfg_ratio",
            "cfg_int",
            "offload_skip_tools",
            "prune_skip_tools",
            "prune_tool_result",
            "resolve_tool_result_max_len",
        ],
    ),
    (
        "命令与进程安全",
        "执行外部命令前做安全判定；跑子进程用安全封装。",
        [
            "check_restricted_write",
            "classify_command",
            "needs_shell",
            "run_safe",
            "run_with_shell",
            "ProcessJob",
        ],
    ),
    (
        "团队与命令注册",
        "读团队状态、注册 function 类型斜杠命令的实现。",
        ["TeamManager", "TemplateManager", "FunctionCommandHandlers"],
    ),
    (
        "线程与宿主控制",
        "后台线程发 UI、重启宿主、清缓存。",
        ["post_to_main", "restart_application", "clear_cache"],
    ),
    (
        "服务商与平台杂项",
        "服务商适配器补请求头、本地 MCP 网关、服务商 UI 元数据。",
        ["resolve_extra_headers", "get_gateway", "get_family", "provider_quota_exclude_keys"],
    ),
]


# 无 docstring 可挂载的符号（类型别名 / 常量）在此手工补充说明
MANUAL_DESC: dict[str, str] = {
    "MessageHandler": "消息处理回调类型别名：``Callable[[MessageEvent], Any]``。网关适配器收到消息后调用它。",
    "PARAM_SCHEMA": "工具参数的 JSON Schema 片段常量。声明 tool 的 parameters 时复用。",
}


def first_doc_line(obj) -> str:
    doc = inspect.getdoc(obj) or ""
    if not doc:
        return ""
    for line in doc.splitlines():
        line = line.strip()
        if line:
            return line
    return ""


def describe(name: str) -> tuple[str, str]:
    """返回 (签名, 用途)。"""
    entry = _SYMBOLS.get(name)
    if entry is None:
        return "", "（未在 _SYMBOLS 中登记）"
    mod_name, sym = entry
    try:
        mod = importlib.import_module(mod_name)
        obj = getattr(mod, sym)
    except Exception as e:  # noqa: BLE001
        return "", f"（导入失败：{type(e).__name__}）"

    origin = f"{mod_name}.{sym}"
    if inspect.isclass(obj):
        try:
            sig = str(inspect.signature(obj))
        except (ValueError, TypeError):
            sig = ""
        doc = first_doc_line(obj)
        kind = "class"
        text = doc or MANUAL_DESC.get(name, "（待补充说明）")
    elif callable(obj):
        try:
            sig = str(inspect.signature(obj))
        except (ValueError, TypeError):
            sig = "(...)"
        doc = first_doc_line(obj)
        kind = "func"
        text = doc or MANUAL_DESC.get(name, "（待补充说明）")
    else:
        sig = ""
        kind = "value"
        tname = type(obj).__name__
        text = f"{tname} 常量/单例"
        # 单例补充：若有 docstring
        doc = first_doc_line(obj)
        if doc:
            text += f"。{doc}"

    return sig, text, kind


def main() -> int:
    lines: list[str] = []
    lines.append("---")
    lines.append(
        "description: SDK 稳定符号 API 参考——106 个可导入符号的签名与用途，按场景分组，"
        "由源码 docstring 自动生成"
    )
    lines.append("---")
    lines.append("")
    lines.append("# SDK 稳定符号 API 参考")
    lines.append("")
    lines.append(
        "`from app.plugins.sdk import <符号名>`。本表由源码 docstring 自动生成，"
        "与实现同源，不会漂移。"
    )
    lines.append("")
    try:
        from app.plugins.capabilities.catalog import CATALOG as _CAP_CATALOG

        _cap_count = len(_CAP_CATALOG)
    except Exception:  # noqa: BLE001 - 文档生成不应因导入失败中断
        _cap_count = 0
    lines.append(
        f"**先查这份表，再查能力池（{_cap_count} 个 ID），最后才考虑越界 import。**"
    )
    lines.append("")

    covered: set[str] = set()
    total = 0
    for title, desc, names in GROUPS:
        present = [n for n in names if n in _STABLE]
        if not present:
            continue
        lines.append(f"## {title}")
        lines.append("")
        lines.append(desc)
        lines.append("")
        lines.append("| 符号 | 签名 | 用途 |")
        lines.append("|---|---|---|")
        for name in present:
            sig, text, kind = describe(name)
            covered.add(name)
            total += 1
            sig_disp = f"`{sig}`" if sig else "—"
            if len(sig_disp) > 90:
                sig_disp = f"`{sig[:80]}…`"
            lines.append(f"| `{name}` | {sig_disp} | {text} |")
        lines.append("")

    # 未归组的 stable 符号
    rest = sorted(_STABLE - covered)
    if rest:
        lines.append("## 其他")
        lines.append("")
        lines.append("| 符号 | 签名 | 用途 |")
        lines.append("|---|---|---|")
        for name in rest:
            sig, text, kind = describe(name)
            total += 1
            sig_disp = f"`{sig}`" if sig else "—"
            if len(sig_disp) > 90:
                sig_disp = f"`{sig[:80]}…`"
            lines.append(f"| `{name}` | {sig_disp} | {text} |")
        lines.append("")

    lines.append("---")
    lines.append("")
    lines.append(f"共 {total} 个稳定符号（`_STABLE` 全部成员）。")
    lines.append("")
    lines.append("## 怎么选")
    lines.append("")
    lines.append("1. **要传数据/返结果** → 数据契约组（`ToolResult` 等）")
    lines.append("2. **要跟随主题配色字号** → 设计 token 组（`Colors` / `scale_font_size`）")
    lines.append("3. **要读写内存状态** → 走能力池（`ctx[\"capabilities\"]`），不是 SDK")
    lines.append("4. **要跨线程碰 UI** → `post_to_main`")
    lines.append("5. **要接 IM 平台** → IM 网关组（继承 `BasePlatformAdapter`）")
    lines.append("6. **上面都没有** → 该能力不存在或不开放，报告用户，别越界 import")
    lines.append("")

    out = "\n".join(lines)
    target = (
        Path(__file__).resolve().parent.parent
        / "plugins/system-skills/skills/plugin-creator/references/sdk-api.md"
    )
    # 行尾按目标文件现状保留：仓库里这份文档是 CRLF，text 模式整篇重写会翻成 LF
    # 产生 238 行全量 diff（见项目约定「CRLF 文件禁 text 模式整篇重写」）。
    eol = b"\r\n" if target.exists() and b"\r\n" in target.read_bytes() else b"\n"
    target.write_bytes(out.replace("\n", eol.decode()).encode("utf-8"))
    print(f"生成 {target}")
    print(f"覆盖 {total} 个 stable 符号（_STABLE 共 {len(_STABLE)} 个）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
