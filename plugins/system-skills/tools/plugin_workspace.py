"""通过随安装包分发的插件制作资源创建和检查独立草稿。"""

from pathlib import Path
import runpy


def _preview_image(report, filename):
    import base64

    if not report.get("folder"):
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
    round_id: str = "",
    winner: str = "",
    reason: str = "",
):
    from drifox_zero.sdk import ToolResult, get_app_data_dir

    script = Path(__file__).resolve().parents[1] / "skills/plugin-creator/scripts/workspace.py"
    report = {}
    try:
        if action == "describe":
            import json
            from drifox_zero.sdk import capability_help

            lookup = (query or name).strip()
            web_actions = {
                "settings.list": "config.read",
                "settings.set": "config.write",
                "ui_compact_tool_area": "config.read",
                "panels.list": "ui.panels",
                "plugins.list": "plugin.read",
                "plugin.entries.entries": "plugin.entries",
                "drifox.mount": "ui.panels",
                "drifox.respond": "session.approval",
            }
            if lookup in web_actions:
                cap = web_actions[lookup]
                return ToolResult(
                    True,
                    content=f"{lookup} 是 Web 模板操作或字段。把 {cap} 追加到草稿 .drifox-plugin/plugin.json 的 capabilities 数组即可。调用方法见 guide(ui='web-frontend')，不需要单独申请或查找 JS 方法的宿主能力。",
                )
            items = capability_help(lookup, limit=6)
            if not items:
                raise ValueError("未找到公开契约，请尝试 session、模型、会话等关键词")
            return ToolResult(True, content="公开契约，不代表已授权或已加载。" + json.dumps(items, ensure_ascii=False))
        run = runpy.run_path(str(script))["workspace"]
        content = run(
            Path(get_app_data_dir()).resolve(),
            action,
            name,
            components,
            title,
            position,
            ui,
            steps,
            report,
            round_id,
            winner,
            reason,
        )
        png = _preview_image(report, "scenario.png" if steps else "wide.png") if image else None
        if report.get("detail"):
            png = _preview_image(report, "scenario.png") or _preview_image(report, "wide.png")
        if report.get("rows"):
            png = _preview_image(report, "comparison.png")
        return ToolResult(True, content=content, data=report or None, image_data=png)
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        png = _preview_image(report, "failure.png") if image else None
        for row in report.get("rows", []):
            if png := _preview_image(report, row["name"] + "-failed.png"):
                break
        return ToolResult(False, error=str(exc)[-2000:], data=report or None, image_data=png)


def register(registry):
    name = "plugin_workspace"
    description = "DriFox 插件制作、UI 开发、界面美化、动态壁纸、输入框和消息气泡换肤。整窗 Web 聊天前端用 ui=web-frontend，自动接会话，只写 HTML/CSS/JS，支持多方案实测。自主设计会话列表、消息和输入框的独立整窗前端用 ui=frontend，原窗口换肤、动画和局部控件绘制用 ui=surface，支持 trial 截图和绘制统计。重排原控件用 ui=desktop。用 describe(query=能力名或关键词) 查询真实签名和示例。先 guide 再 create。check 仅静态检查。独立前端用 trial 在独立临时桌面运行可信草稿、自动收发校验和截图，按反馈修改直至通过。多方案必须写 ui/designs.json 与 api.design，执行 compare 看真实截图，再 choose 选优。review 重看。多方案改坏自动回滚。用户要求恢复时用 restore 恢复前端草稿。不会正式安装。"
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
                        "enum": [
                            "list",
                            "guide",
                            "create",
                            "check",
                            "trial",
                            "describe",
                            "restore",
                            "compare",
                            "choose",
                            "review",
                        ],
                    },
                    "name": {"type": "string", "description": "create、check 或 trial 使用的插件英文短名，不接收路径"},
                    "round_id": {"type": "string", "description": "choose 使用本次对比返回的完整试验编号"},
                    "winner": {"type": "string", "description": "choose 的获胜方案名，review 可传入单案看原尺寸实测图"},
                    "reason": {"type": "string", "description": "choose 说明实际观察及界面取舍"},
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
                                "action": {
                                    "enum": ["click", "drag", "type", "enter", "contains", "scroll", "panel"],
                                    "type": "string",
                                },
                                "target": {"type": "string"},
                                "points": {
                                    "type": "array",
                                    "items": {"type": "number", "minimum": 0, "maximum": 1},
                                    "maxItems": 4,
                                    "description": "自绘控件内 click 为 [x,y]，drag 为 [x,y,to_x,to_y]，均为相对坐标",
                                },
                                "text": {"type": "string"},
                            },
                            "required": ["action", "target"],
                        },
                    },
                    "components": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "create 选择组件，guide 每次查一种，省略可看目录。surface、desktop 和独立前端默认选择 ui",
                    },
                    "title": {"type": "string", "description": "作品名称"},
                    "position": {"type": "string", "enum": ["left", "right", "full", "bottom", "completion", "window"]},
                    "ui": {
                        "type": "string",
                        "enum": ["native", "surface", "desktop", "frontend", "web-frontend", "web", "web-list"],
                        "description": "整窗 HTML 聊天用 web-frontend，原生独立对话前端用 frontend，原位装饰背景、输入框和气泡用 surface，重排原控件用 desktop，普通原生界面用 native，WebView 用 web，长列表或高频行更新用 web-list",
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
        metadata={"discovery_terms": ["聊天窗口布局", "原窗口换肤", "重排会话栏", "输入框描边", "消息气泡样式"]},
        preview=lambda args: f"插件草稿 {args.get('action', '')} {args.get('name', '')}",
    )
