"""从已注册表单读取模型选择，不枚举文件或返回供应商连接参数。"""

import re

from ..dependencies import config_schemas, plugin_config_store
from ..widgets.cards.settings.model_picker import FOLLOW_LABEL

_TOPIC = re.compile(r"供应商|服务商|模型|provider|model|llm", re.I)
_PRIVATE_VALUE = re.compile(r"://|[?&#=]|(?:^|[:\s])(?:sk-|bearer\s)|api[_-]?key|password|token\s*:", re.I)


def model_query(query):
    return bool(_TOPIC.search(query))


def _public(value):
    if not isinstance(value, str) or not value.isprintable() or len(value) > 160 or _PRIVATE_VALUE.search(value):
        return ""
    return value.strip()


def _selection(key, title, raw, fallback, required=False):
    row = dict(key=key, title=title[:80], type="model", writable=False, required=required)
    if not raw:
        row.update(value="", status="待配置" if required else fallback[:80])
    elif value := _public(raw):
        provider, sep, model = value.partition(":")
        row.update(value=value, status="已指定", provider=provider if sep else "", model=model if sep else value)
    else:
        row["status"] = "已设置，值未展示"
    return row


def readable(field):
    return field.type == "model" and not field.hidden and not field.env and not re.search(
        r"secret|password|passwd|key|token|credential|cookie|authorization|密码|密钥|令牌|凭证", field.key + " " + field.label, re.I
    )


def selections(schema, store):
    name = schema.plugin_name
    fields = {f.key: f for f in schema.form_fields if readable(f)}
    # 子代理使用动态档案覆盖旧四档。只读取 SDK 规范化后的名称与模型，不返回原始 JSON。
    profiles = schema.get_field("model_profiles") if name == "system-subagent" else None
    if profiles and not profiles.hidden and not profiles.env and profiles.type == "textarea":
        from drifox_zero.sdk import MODEL_TIERS, normalize_model_profiles

        legacy = {}
        for tier in MODEL_TIERS:
            if field := fields.pop("model_" + tier, None):
                legacy[tier] = store.get(name, field.key)
        tiered = store.get(name, "tiered_models") is True
        for profile in normalize_model_profiles(store.get(name, profiles.key), legacy):
            row = _selection(profiles.key, profile["label"], profile["model"], "跟随统一模型")
            yield dict(row, profile=profile["id"], tiered_models=tiered)
    for f in fields.values():
        yield _selection(f.key, f.label, store.get(name, f.key), f.placeholder or FOLLOW_LABEL, f.required)


def inventory(cfg, plugin, query, page, scope):
    schemas = config_schemas.list_schemas()
    if plugin:
        schemas = [s for s in schemas if s.plugin_name == plugin]
        if not schemas:
            raise ValueError("未找到该插件的注册表单，请核对插件 ID")
    store = plugin_config_store.PluginConfigStore()
    rows = []
    for schema in sorted(schemas, key=lambda s: s.plugin_name):
        for row in selections(schema, store):
            rows.append(dict(plugin=schema.plugin_name, section=schema.title[:80], **row))
    # 自然语言中的通用词不应掩盖其他插件。命中特定插件或用途时优先列在前面。
    terms = [s for s in _TOPIC.split(query) if len(s.strip()) >= 2]
    if terms:
        rows.sort(key=lambda r: not any(
            t.strip() in " ".join((r["plugin"], r["section"], r["title"], r["key"])).casefold() for t in terms
        ))
    size = 32
    start = (page - 1) * size
    result = dict(
        scope="models", items=rows[start:start + size], total=len(rows), page=page,
        plugins=len({r["plugin"] for r in rows}), has_more=start + size < len(rows),
        note="只读。范围为已注册的公开模型选择器及子代理档案，含可选覆盖项。仅 required=true 且未设置表示必填待配置。"
             "分级关闭时档案不生效。已指定不代表连接可用。自绘界面未声明的字段不在此表内。",
    )
    result["coverage"] = {
        "registered_forms": len(schemas),
        "model_fields": len(rows),
        "required_missing": sum(r["status"] == "待配置" for r in rows),
        "complete": start == 0 and not result["has_more"],
        "source": "运行中已注册的插件配置表单。已跨插件检索，普通设置、插件目录和逐项详情不会增加模型选择器。",
    }
    if not plugin and scope != "plugins":
        providers = cfg.llm_saved_providers.value
        providers = providers if isinstance(providers, dict) else {}
        default = providers.get(cfg.llm_selected_model.value)
        default = default if isinstance(default, dict) else {}
        result["app"] = {
            "location": "系统设置 → 供应商，添加或管理模型并设为默认。当前会话在输入框下方选择模型。",
            "saved_providers": len(providers),
            "default_provider": _public(default.get("name") or default.get("provider_name")),
            "default_model": _public(default.get("模型名称")),
        }
    if scope == "app" and not plugin:
        return dict(scope="app", app=result["app"], items=[], total=0, has_more=False,
                    note="软件的供应商和默认模型见 app。插件模型统一用 scope=models 查询。")
    return result
