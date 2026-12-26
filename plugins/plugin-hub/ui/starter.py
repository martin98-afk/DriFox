"""从随插件提供的源文件生成完整独立的小工具。只接受已知模板和展示参数。"""

import json
from pathlib import Path

from .studio import PLACEMENTS

STARTERS = {
    "checklist": ("待办清单", "添加一件事，再勾选它。试用内容不会带入正式清单。", "M6 12l4 4 8-9"),
    "focus": ("专注钟", "选「体验 5 秒」再点「开始」，试试暂停和继续。", "M12 7v5l3 2M12 4a8 8 0 1 0 .01 0"),
    "lines": ("文本整理", "点「填入示例」，切换去重开关，对比结果。", "M6 7h12M6 12h8M6 17h10"),
}

COLORS = ("#285ecb", "#087864", "#b74b21", "#8042b6")


def create_starter(session, key: str, position: str, title: str, color: str) -> tuple[str, str]:
    if key not in STARTERS or position not in PLACEMENTS or color not in COLORS:
        raise ValueError("请重新选择模板、位置和颜色。")
    default, hint, glyph = STARTERS[key]
    title = title.strip() or default
    if not title.isprintable() or len(title) > 24:
        raise ValueError("请用 24 个字以内的单行名称。")
    name = f"my-{key}-{session.folder.name[:8]}"
    root = session.work / name
    ui = root / "ui"
    ui.mkdir(parents=True)
    source = Path(__file__).resolve().parents[1] / "templates"
    for src, dst in (("base", "base"), (key, "page")):
        (ui / f"{dst}.py").write_bytes((source / f"{src}.py").read_bytes())
    register = (
        "registry.register_window(plugin_name=NAME, window_id=NAME, widget_class=Plugin, title=TITLE)"
        if position == "window"
        else f"registry.register_floating_card(NAME, NAME, Plugin, container={position!r}, title=TITLE)"
    )
    capabilities = ["storage.data_dir"] if key == "checklist" else []
    # 用同一份能力声明生成插件入口与清单。模板本身不读取宿主数据。
    imports = "from app.plugins.sdk import caps_for\n\n" if capabilities else ""
    storage = f', storage=caps_for({capabilities[0]!r}, plugin=NAME, surface="ui")' if capabilities else ""
    entry = f"""{imports}from .page import Page

NAME = {name!r}
TITLE = {title!r}


class Plugin(Page):
    def __init__(self, parent=None):
        super().__init__(NAME, TITLE, {color!r}, parent{storage})


def register_ui(registry):
    {register}
"""
    (ui / "__init__.py").write_bytes(entry.encode())
    icon = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 24 24">'
        f'<rect width="24" height="24" rx="7" fill="{color}"/>'
        f'<path d="{glyph}" fill="none" stroke="white" stroke-width="2" stroke-linecap="round"/></svg>'
    )
    (root / "icon.svg").write_bytes(icon.encode())
    manifest = {
        "name": name,
        "display_name": {"zh": title},
        "version": "0.1.0",
        "api_version": 2,
        "description": default,
        "components": {"ui": True},
        "icon": "icon.svg",
        "capabilities": capabilities,
    }
    meta = root / ".drifox-plugin"
    meta.mkdir()
    (meta / "plugin.json").write_bytes((json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode())
    return title, hint
