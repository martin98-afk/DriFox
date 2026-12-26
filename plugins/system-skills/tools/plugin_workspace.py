"""通过随安装包分发的插件制作资源创建和检查独立草稿。"""

from pathlib import Path
import runpy


def _workspace(
    action: str, name: str = "", components=None, title: str = "", position: str = "right", ui: str = "native"
):
    from app.plugins.sdk import ToolResult, get_app_data_dir

    script = Path(__file__).resolve().parents[1] / "skills/plugin-creator/scripts/workspace.py"
    try:
        run = runpy.run_path(str(script))["workspace"]
        content = run(Path(get_app_data_dir()).resolve(), action, name, components, title, position, ui)
        return ToolResult(True, content=content)
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        return ToolResult(False, error=str(exc)[:1500])


def register(registry):
    name = "plugin_workspace"
    description = "DriFox 插件制作。列出草稿、查询随包组件契约、创建独立目录或静态检查，不运行或安装草稿。"
    schema = {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "guide", "create", "check"]},
                    "name": {"type": "string", "description": "create 或 check 使用的插件英文短名，不接收路径"},
                    "components": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "create 选择一种或多种组件，guide 每次查一种，省略可看目录",
                    },
                    "title": {"type": "string", "description": "作品名称"},
                    "position": {"type": "string", "enum": ["left", "right", "full", "bottom", "completion", "window"]},
                    "ui": {
                        "type": "string",
                        "enum": ["native", "web", "web-list"],
                        "description": "原生界面用 native，WebView 用 web，长列表或高频行更新用 web-list",
                    },
                },
                "required": ["action"],
            },
        },
    }
    registry.register(
        name,
        schema,
        impl=_workspace,
        danger="dangerous",
        icon="插件",
        cn_name="制作插件",
        group="插件开发",
        description=description,
        aliases=["PluginWorkspace"],
        preview=lambda args: f"插件草稿 {args.get('action', '')} {args.get('name', '')}",
    )
