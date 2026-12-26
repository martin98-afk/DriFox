"""「插件扩展」里的制作需求。页面只传选择和文字，宿主入口由 Python 重新核对。"""

from __future__ import annotations

PLACEMENTS = {
    "left": "左侧栏",
    "right": "右侧工作台",
    "bottom": "下方停靠区",
    "full": "聊天区",
    "completion": "输入框上方的悬浮层",
    "window": "独立窗口",
}


def editable_entries(api: dict, reader: dict) -> list[dict]:
    """只提供已加载的用户插件。固定后仍能从制作页继续修改。"""
    get = reader.get("get")
    entries = api.get("entries")
    if not callable(get) or not callable(entries):
        return []
    targets = {}
    for entry in entries():
        plugin = entry.get("plugin_name")
        if not plugin or plugin in targets or entry.get("key", "").startswith("popout:"):
            continue
        info = get(plugin)
        if info is None or info.is_system or getattr(info, "overridden_by", "") == "system":
            continue
        targets[plugin] = {"plugin": plugin, "title": entry.get("title") or plugin}
    return list(targets.values())


def make_request(brief: str, position: str, target: dict | None) -> tuple[str, str, str]:
    """用户需求留在编辑器，技术约定作为可独立删除的引用。"""
    if not isinstance(brief, str) or not 1 <= len(brief.strip()) <= 2000:
        raise ValueError("请用 1 到 2000 个字描述想做的功能。")
    if target:
        name = target["plugin"]
        prompt = f"/ui-plugin-creator 修改现有插件 {name}，{brief.strip()}"
        label = f"修改 {name}"
        task = (
            f"目标是当前用户已安装的插件 {name}。核对清单和实际加载目录后，在原插件上修改。"
            "保留用户数据、入口、使用习惯和无关改动，不要用示例或另一份同名插件替代原实现。"
        )
    else:
        prompt = f"/plugin-creator 帮我制作一个 DriFox UI 插件，{brief.strip()}"
        label = "UI 插件"
        task = (
            "结合 ui-plugin-creator 技能制作完整可运行的插件。优先从该技能 scripts/scaffold_ui.py 的"
            "匹配模板起步，落实用户功能后移除示例。选择未占用的插件名，先在临时目录验证，再放到用户插件目录。"
        )
    if position == "keep" and target:
        location = "保留当前入口和默认显示位置。"
    elif position in PLACEMENTS:
        registration = "register_window" if position == "window" else f'register_floating_card(container="{position}")'
        location = f"默认位置为{PLACEMENTS[position]}，使用 {registration}。"
        if position == "completion":
            location += "它跟随输入草稿，按会话隔离。未经用户操作不要覆盖原文。"
        label += " · " + PLACEMENTS[position]
    else:
        raise ValueError("请选择可用的显示位置。")
    return prompt, label, "\n".join((
        task,
        location,
        "使用公开 SDK 和最小能力声明。根据功能选择原生 PyQt5 或 SDK 的 Servo WebView，禁止引入 QFW。"
        "适配深浅色、窄宽布局和键盘操作。使用宿主抓手，换位不要重置输入、选择和滚动。",
        "检查清单、导入、真实注册及主要交互。能运行时用 scripts/preview_ui.py 生成实际页面截图并展示，"
        "告知用户在哪里打开、如何继续修改。明确区分已验证、未验证和需要重启的部分。",
    ))
