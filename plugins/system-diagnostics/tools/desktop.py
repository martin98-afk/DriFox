"""在调用会话中按需查询桌面。工具进程不操作任何 Qt 对象。"""

import json

from drifox_zero.sdk import ToolResult


def _inspect(ctx, action, options):
    key = "service.qt_frontend:desktop_inspect"
    pool = ctx.get("capabilities") or {}
    if ctx.get("is_subagent_call") or key not in pool:
        return ToolResult(False, error="当前会话没有桌面读取权限，请在 DriFox 桌面主对话中查询。")
    try:
        data = pool[key](session=ctx.get("session_id") or "", action=action, params=options)
    except (ValueError, PermissionError, TimeoutError, RuntimeError) as exc:
        return ToolResult(False, error=str(exc))
    except Exception as exc:
        return ToolResult(False, error=f"读取桌面失败（{type(exc).__name__}）")
    return ToolResult(True, content=json.dumps(data, ensure_ascii=False), data=data)


def _ui(tool_ctx, **kwargs):
    return _inspect(tool_ctx, "ui", kwargs)


def _settings(tool_ctx, **kwargs):
    return _inspect(tool_ctx, "settings", kwargs)


def register(registry):
    def add(name, title, description, properties, impl, terms):
        params = {"type": "object", "properties": properties, "additionalProperties": False}
        fn = {"name": name, "description": description, "parameters": params}
        registry.register(
            name,
            {"type": "function", "function": fn},
            impl=impl,
            danger="safe",
            icon="工具",
            cn_name=title,
            group="桌面设置",
            description=description,
            metadata={"discovery_terms": terms, "legacy_services": ()},
        )

    query = {"type": "string", "maxLength": 100, "description": "中文关键词或准确标识，省略看总览"}
    add(
        "drifox_ui",
        "查看当前界面",
        "感知当前 DriFox 窗口、设置页、侧栏、工作台、可见控件和焦点。按 query 找控件位置、状态和装饰目标。"
        "不截屏，不读取草稿、消息或其他会话。位置是窗口内逻辑像素。",
        {"query": query},
        _ui,
        ["我在哪个页面", "当前界面有什么", "查看窗口布局", "按钮在哪里", "控件位置"],
    )
    add(
        "drifox_settings",
        "查询软件设置与插件配置",
        "DriFox 当前软件和插件设置的权威查询入口。查询配置优先用此工具，无需搜索项目文件。关键词默认跨软件和插件搜索。"
        "供应商与模型配置用 scope=models，含软件和全部公开选择、现值与跟随规则。coverage.complete 为真时已查全。"
        "scope=model_options 按 query 查启用的供应商和模型，如厂商名加模型名。"
        "全部插件统一模型用 manage_settings(key=plugin_models,expected=模型清单的 revision,value=候选原值)。"
        "新增子代理等级先查 scope=models,plugin=system-subagent，再用 manage_settings 的 add_model_profile。"
        "scope=plugins 查插件目录，传 plugin 查详情，翻页照用 next。普通字段 expected 填当前 value。",
        {
            "query": query,
            "scope": {"type": "string", "enum": ["auto", "app", "plugins", "models", "model_options"]},
            "plugin": {"type": "string", "description": "准确插件 ID，可省略 scope"},
            "page": {"type": "integer", "minimum": 1},
        },
        _settings,
        [
            "供应商和模型配置",
            "模型设置",
            "服务商",
            "系统设置",
            "修改软件设置",
            "更改插件配置",
            "通知声音",
            "深色模式",
            "回车换行",
            "界面字号",
        ],
    )
