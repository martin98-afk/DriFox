"""Build a chat draft from trusted registration and installed plugin metadata."""

import json


def write_plugin_edit_draft(host, plugin, title, *, entry="", position=""):
    from app.plugins.capabilities.providers.ui_core import _input_write
    from app.plugins.managers.plugin_manager import PluginManager
    from app.plugins.ui_trial import UITrial

    info = PluginManager.get_instance().get_plugin(plugin)
    if info is None:
        raise ValueError("插件已不在安装列表中")
    details = [
        f"插件：{title or plugin}",
        f"标识：{plugin}",
        f"版本：{info.version}",
        f"说明：{info.description}",
        f"入口：{entry or '未指定'}",
        f"当前位置：{position or '原位'}",
    ]
    # 只取公开清单字段，不附带配置、环境变量、凭据或用户数据。
    fields = ('name', 'display_name', 'version', 'description', 'author', 'components', 'capabilities')
    manifest = {key: info.manifest[key] for key in fields if key in info.manifest}
    details.append("公开清单（仅供参考）：\n" + json.dumps(manifest, ensure_ascii=False, indent=2)[:12000])
    trial = None
    if info.plugin_type == "user" and info.overridden_by != "system" and set(info.components) == {"ui"}:
        trial = UITrial(plugin)
        details.extend((
            f"试制副本：{trial.work / plugin}",
            f"公开接口：{trial.folder / 'API.md'}；请求：{trial.work / 'request.json'}；回执：{trial.folder / 'reply.json'}。",
            "请按用户在聊天框里补充的意见，只改试制副本，保留入口、现有位置和其他功能。"
            '跳过 create；修改后按随包 API 提交 action=stage 和递增 id，再检查回执。'
            "请用户在插件扩展的灵感位试用；不得改动、重载或安装正式插件，除非用户在那里确认安装。",
        ))
        trial.remember({"title": title, "brief": f"修改 {title}", "placement": "保持原位", "waiting": True})
    else:
        details.extend((
            f"安装位置：{info.path}",
            "这不是可由灵感位覆盖安装的用户 UI 插件。按用户意见说明可行的改动；如需实现，"
            "只使用独立的可编辑源码或工作副本，不直接覆盖安装目录，不读取配置、凭据或用户数据。",
        ))
    _input_write(host)(
        "", focus=True, context_title=f"修改插件 · {title or plugin}", context_text="\n\n".join(details)
    )
    if trial is not None:
        from app.core.infra.ui_event_bus import UIEventBus

        UIEventBus.get_instance().publish("plugin.edit_draft_created", folder=trial.folder.name)
