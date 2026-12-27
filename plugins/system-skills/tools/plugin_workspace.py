"""通过随安装包分发的插件制作资源创建和检查独立草稿。"""

from pathlib import Path
import runpy


def _preview_image(report, filename):
    import base64

    if not report:
        return None
    screen = Path(report["folder"]) / filename
    if screen.is_file() and screen.stat().st_size <= 3 * 1024 * 1024:
        return {"mime": "image/png", "data": base64.b64encode(screen.read_bytes()).decode("ascii")}
    return None


def _workspace(
    action: str,
    name: str = "",
    components=None,
    title: str = "",
    position: str = "right",
    ui: str = "native",
    query: str = "",
    steps=None,
    image: bool = False,
):
    from drifox_zero.sdk import ToolResult, get_app_data_dir

    script = Path(__file__).resolve().parents[1] / "skills/plugin-creator/scripts/workspace.py"
    report = {}
    try:
        if action == "describe":
            import json
            from drifox_zero.sdk import capability_help

            items = capability_help(query or name, limit=6)
            if not items:
                raise ValueError("未找到公开契约，请尝试 session、模型、会话等关键词")
            return ToolResult(True, content="公开契约，不代表已授权或已加载。" + json.dumps(items, ensure_ascii=False))
        run = runpy.run_path(str(script))["workspace"]
        content = run(Path(get_app_data_dir()).resolve(), action, name, components, title, position, ui, steps, report)
        png = _preview_image(report, "scenario.png" if steps else "wide.png") if image else None
        return ToolResult(True, content=content, data=report or None, image_data=png)
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        png = _preview_image(report, "failure.png") if image else None
        return ToolResult(False, error=str(exc)[-2000:], data=report or None, image_data=png)


def register(registry):
    name = "plugin_workspace"
    description = "DriFox 插件制作。自主设计会话列表、消息和输入框的独立整窗前端用 ui=frontend，复用原控件用 ui=desktop。用 describe(query=能力名或关键词) 查询真实签名和示例。先 guide 再 create。check 仅静态检查。独立前端用 trial 在独立临时桌面运行可信草稿、自动收发校验和截图，按反馈修改直至通过。失败保留上次通过版，用户要求恢复时用 restore 恢复前端草稿。不会正式安装。"
    schema = {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "guide", "create", "check", "trial", "describe", "restore"],
                    },
                    "name": {"type": "string", "description": "create、check 或 trial 使用的插件英文短名，不接收路径"},
                    "query": {
                        "type": "string",
                        "description": "describe 使用，例如 session.command、session.active、模型",
                    },
                    "image": {
                        "type": "boolean",
                        "description": "trial 取回预览 PNG。纯文本模型请保留默认 false，读取几何和动画指标。",
                    },
                    "steps": {
                        "type": "array",
                        "maxItems": 12,
                        "description": "trial 新建频道后在草稿界面追加的操作，target 使用唯一 objectName",
                        "items": {
                            "type": "object",
                            "properties": {
                                "action": {"enum": ["click", "type", "enter", "contains"], "type": "string"},
                                "target": {"type": "string"},
                                "text": {"type": "string"},
                            },
                            "required": ["action", "target"],
                        },
                    },
                    "components": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "create 选择组件，guide 每次查一种，省略可看目录。desktop 和 frontend 默认选择 ui",
                    },
                    "title": {"type": "string", "description": "作品名称"},
                    "position": {"type": "string", "enum": ["left", "right", "full", "bottom", "completion", "window"]},
                    "ui": {
                        "type": "string",
                        "enum": ["native", "desktop", "frontend", "web", "web-list"],
                        "description": "独立对话前端用 frontend，复用原控件换装用 desktop，普通原生界面用 native，WebView 用 web，长列表或高频行更新用 web-list",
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
